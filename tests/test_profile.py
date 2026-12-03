"""
Tests for profile.py — user profile load/save and personalized RDA computation.
"""

import json
import pathlib

import pytest

import profile as _profile
from profile import (
    UserProfile, compute_rda, compute_optimal, compute_optimal_defaults,
    compute_upper_limits, get_max_limits,
    load_profile, save_profile, bmr,
    format_weight, format_height,
    lb_to_kg, kg_to_lb, ftin_to_cm, cm_to_ftin,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def male_35():
    return UserProfile(age=35, sex="male", weight_kg=80.0, height_cm=178.0,
                       activity_level="moderate")


@pytest.fixture()
def female_55():
    return UserProfile(age=55, sex="female", weight_kg=65.0, height_cm=163.0,
                       activity_level="light")


@pytest.fixture()
def other_25():
    return UserProfile(age=25, sex="other", weight_kg=70.0, height_cm=170.0,
                       activity_level="active")


# ---------------------------------------------------------------------------
# load_profile / save_profile
# ---------------------------------------------------------------------------

class TestLoadSave:
    def test_load_returns_none_when_no_file(self):
        # autouse fixture sets _PROFILES_DIR to a temp dir with a Default profile;
        # remove it so there are no profiles at all.
        for f in _profile._PROFILES_DIR.glob("*.json"):
            f.unlink()
        assert load_profile() is None

    def test_roundtrip(self, male_35):
        # Profile name field drives the filename; autouse fixture has already set
        # _PROFILES_DIR to a temp directory.
        p = UserProfile(age=35, sex="male", weight_kg=80.0, height_cm=178.0,
                        activity_level="moderate", name="TestRoundtrip")
        save_profile(p)
        loaded = load_profile("TestRoundtrip")
        assert loaded is not None
        assert loaded.age == 35
        assert loaded.sex == "male"
        assert loaded.weight_kg == pytest.approx(80.0)
        assert loaded.height_cm == pytest.approx(178.0)
        assert loaded.activity_level == "moderate"

    def test_save_creates_profiles_dir(self, tmp_path, monkeypatch):
        # Verify save_profile() creates _PROFILES_DIR when it doesn't exist.
        new_dir = tmp_path / "deep" / "profiles"
        monkeypatch.setattr(_profile, "_PROFILES_DIR", new_dir)
        p = UserProfile(age=30, sex="male", weight_kg=75.0, height_cm=175.0,
                        activity_level="sedentary", name="Default")
        save_profile(p)
        assert (new_dir / "Default.json").exists()

    def test_load_returns_none_on_corrupt_file(self):
        (_profile._PROFILES_DIR / "Default.json").write_text("not valid json")
        assert load_profile() is None

    def test_load_returns_none_on_missing_keys(self):
        (_profile._PROFILES_DIR / "Default.json").write_text(json.dumps({"age": 30}))
        assert load_profile() is None

    def test_save_writes_valid_json(self, male_35):
        p = UserProfile(age=35, sex="male", weight_kg=80.0, height_cm=178.0,
                        activity_level="moderate", name="WriteTest")
        save_profile(p)
        data = json.loads((_profile._PROFILES_DIR / "WriteTest.json").read_text())
        assert data["age"] == 35
        assert data["sex"] == "male"


class TestProfileFileCrud:
    """rename_profile()/delete_profile()/get_profile_file() had ZERO test
    coverage until a mutation-testing pass (TESTING-ROADMAP.md item #5)
    found it — real, if lower-stakes than a nutrient-math gap (worst case
    here is a broken rename/delete, not a wrong displayed nutrient value)."""

    def test_delete_profile_removes_file_and_returns_true(self):
        p = UserProfile(age=30, sex="male", weight_kg=75.0, height_cm=175.0,
                        activity_level="sedentary", name="ToDelete")
        save_profile(p)
        assert (_profile._PROFILES_DIR / "ToDelete.json").exists()
        assert _profile.delete_profile("ToDelete") is True
        assert not (_profile._PROFILES_DIR / "ToDelete.json").exists()

    def test_delete_profile_returns_false_when_missing(self):
        assert _profile.delete_profile("NeverExisted") is False

    def test_rename_profile_moves_file_and_updates_name_field(self):
        p = UserProfile(age=30, sex="male", weight_kg=75.0, height_cm=175.0,
                        activity_level="sedentary", name="OldName")
        save_profile(p)
        assert _profile.rename_profile("OldName", "NewName") is True
        assert not (_profile._PROFILES_DIR / "OldName.json").exists()
        data = json.loads((_profile._PROFILES_DIR / "NewName.json").read_text())
        assert data["name"] == "NewName"

    def test_rename_profile_returns_false_when_old_name_missing(self):
        assert _profile.rename_profile("DoesNotExist", "Whatever") is False

    def test_rename_profile_returns_false_when_new_name_already_taken(self):
        for name in ("A", "B"):
            save_profile(UserProfile(age=30, sex="male", weight_kg=75.0, height_cm=175.0,
                                     activity_level="sedentary", name=name))
        assert _profile.rename_profile("A", "B") is False
        # Neither file touched by the rejected rename.
        assert (_profile._PROFILES_DIR / "A.json").exists()
        assert (_profile._PROFILES_DIR / "B.json").exists()

    def test_get_profile_file_points_at_active_profile(self):
        # get_active_profile_name() only honors the stored active name if
        # that profile file actually exists — must save it first.
        save_profile(UserProfile(age=30, sex="male", weight_kg=75.0, height_cm=175.0,
                                 activity_level="sedentary", name="SomeActiveProfile"))
        _profile.set_active_profile_name("SomeActiveProfile")
        assert _profile.get_profile_file() == _profile._PROFILES_DIR / "SomeActiveProfile.json"


# ---------------------------------------------------------------------------
# BMR
# ---------------------------------------------------------------------------

class TestBMR:
    def test_male_bmr(self):
        p = UserProfile(age=35, sex="male", weight_kg=80.0,
                        height_cm=178.0, activity_level="sedentary")
        # 10*80 + 6.25*178 - 5*35 + 5 = 800 + 1112.5 - 175 + 5 = 1742.5
        assert bmr(p) == pytest.approx(1742.5)

    def test_female_bmr(self):
        p = UserProfile(age=35, sex="female", weight_kg=65.0,
                        height_cm=163.0, activity_level="sedentary")
        # 10*65 + 6.25*163 - 5*35 - 161 = 650 + 1018.75 - 175 - 161 = 1332.75
        assert bmr(p) == pytest.approx(1332.75)

    def test_other_bmr_is_midpoint(self):
        p_m = UserProfile(age=35, sex="male",   weight_kg=70.0,
                          height_cm=170.0, activity_level="sedentary")
        p_f = UserProfile(age=35, sex="female", weight_kg=70.0,
                          height_cm=170.0, activity_level="sedentary")
        p_o = UserProfile(age=35, sex="other",  weight_kg=70.0,
                          height_cm=170.0, activity_level="sedentary")
        assert bmr(p_o) == pytest.approx((bmr(p_m) + bmr(p_f)) / 2)


# ---------------------------------------------------------------------------
# compute_rda — structure
# ---------------------------------------------------------------------------

class TestComputeRdaStructure:
    def test_returns_dict(self, male_35):
        rda = compute_rda(male_35)
        assert isinstance(rda, dict)

    def test_calories_present(self, male_35):
        rda = compute_rda(male_35)
        assert "calories" in rda

    def test_value_unit_type_tuple(self, male_35):
        rda = compute_rda(male_35)
        for key, entry in rda.items():
            assert len(entry) == 3, f"{key}: expected 3-tuple"
            val, unit, rda_type = entry
            assert isinstance(val, float)
            assert isinstance(unit, str)
            assert rda_type in ("target", "minimum", "limit", "goal"), f"{key}: bad type '{rda_type}'"

    def test_sodium_is_limit(self, male_35):
        rda = compute_rda(male_35)
        assert rda["sodium_mg"][2] == "limit"

    def test_protein_is_minimum(self, male_35):
        rda = compute_rda(male_35)
        assert rda["protein_g"][2] == "minimum"

    def test_calories_is_target(self, male_35):
        rda = compute_rda(male_35)
        assert rda["calories"][2] == "target"

    def test_all_values_positive(self, male_35):
        rda = compute_rda(male_35)
        for key, (val, _, _) in rda.items():
            assert val > 0, f"{key} should be > 0"

    def test_essential_nutrients_present(self, male_35):
        rda = compute_rda(male_35)
        for key in ("protein_g", "fiber_g", "calcium_mg", "iron_mg",
                    "vitamin_c_mg", "vitamin_d_mcg", "b12_mcg"):
            assert key in rda, f"Missing {key}"


# ---------------------------------------------------------------------------
# compute_optimal / get_max_limits
# ---------------------------------------------------------------------------

class TestComputeOptimal:
    def test_empty_when_unset(self, male_35):
        assert compute_optimal(male_35) == {}

    def test_only_configured_nutrients_present(self, male_35):
        male_35.optimal_targets = {"vitamin_d_mcg": 50.0}
        optimal = compute_optimal(male_35)
        assert set(optimal.keys()) == {"vitamin_d_mcg"}

    def test_value_unit_type_tuple(self, male_35):
        male_35.optimal_targets = {"vitamin_d_mcg": 50.0}
        val, unit, rda_type = compute_optimal(male_35)["vitamin_d_mcg"]
        assert val == 50.0
        assert unit == "mcg"
        assert rda_type == "target"


class TestComputeOptimalDefaults:
    def test_expected_nutrients_and_values(self, male_35):
        # Under 75: no vitamin D default (Endocrine Society 2024 suggests
        # against going above the RDA), only EPA and DHA.
        assert compute_optimal_defaults(male_35) == {
            "omega3_epa_mg": 250.0,
            "omega3_dha_mg": 250.0,
        }

    @pytest.mark.parametrize("age, vitamin_d", [(74, None), (75, 23.0), (90, 23.0)])
    def test_vitamin_d_default_only_from_75(self, age, vitamin_d):
        p = UserProfile(age=age, sex="female", weight_kg=60, height_cm=160, activity_level="light")
        assert compute_optimal_defaults(p).get("vitamin_d_mcg") == vitamin_d

    def test_excludes_amino_acids(self, male_35):
        defaults = compute_optimal_defaults(male_35)
        assert not any(k.startswith("aa_") for k in defaults)

    def test_same_for_either_sex_under_75(self, male_35, female_55):
        assert compute_optimal_defaults(male_35) == compute_optimal_defaults(female_55)


class TestComputeUpperLimits:
    def test_expected_nutrients_and_values(self, male_35):
        # male_35 is under 51 (calcium 2500) and under 70 (phosphorus 4000) —
        # the two age-banded nutrients, at their under-the-threshold values.
        uls = compute_upper_limits(male_35)
        assert uls == {
            "calcium_mg": 2500.0,
            "phosphorus_mg": 4000.0,
            "iron_mg": 45.0,
            "zinc_mg": 40.0,
            "iodine_mcg": 1100.0,
            "selenium_mcg": 400.0,
            "vitamin_a_mcg": 3000.0,
            "vitamin_c_mg": 2000.0,
            "vitamin_d_mcg": 100.0,
            "vitamin_e_mg": 1000.0,
            "b6_mg": 100.0,
            "choline_mg": 3500.0,
        }

    def test_fixed_regardless_of_sex(self, female_55):
        # female_55 and a same-age male should match — no UL in the table
        # differs by sex, only by age (calcium, phosphorus).
        male_55 = UserProfile(age=55, sex="male", weight_kg=80.0, height_cm=178.0,
                              activity_level="moderate")
        assert compute_upper_limits(male_55) == compute_upper_limits(female_55)

    def test_calcium_drops_at_51(self, male_35, female_55):
        assert compute_upper_limits(male_35)["calcium_mg"] == 2500.0
        assert compute_upper_limits(female_55)["calcium_mg"] == 2000.0

    def test_phosphorus_drops_at_70(self, female_55):
        under_70 = compute_upper_limits(female_55)["phosphorus_mg"]
        over_70 = UserProfile(age=75, sex="female", weight_kg=65.0, height_cm=163.0,
                              activity_level="light")
        assert under_70 == 4000.0
        assert compute_upper_limits(over_70)["phosphorus_mg"] == 3000.0

    def test_no_ul_for_nutrients_marked_nd_in_dri_tables(self, male_35):
        uls = compute_upper_limits(male_35)
        for key in ("potassium_mg", "thiamin_mg", "riboflavin_mg", "b12_mcg", "vitamin_k_mcg"):
            assert key not in uls

    def test_no_ul_for_magnesium_since_dri_ul_is_supplement_only(self, male_35):
        assert "magnesium_mg" not in compute_upper_limits(male_35)


class TestMaxLimits:
    def test_returns_built_in_upper_limits_when_unset(self, male_35):
        # Built-in ULs (iron, zinc, vitamin A, B6, iodine, selenium) apply
        # automatically even when the user has configured nothing themselves.
        assert get_max_limits(male_35) == compute_upper_limits(male_35)

    def test_user_configured_limit_added_alongside_built_ins(self, male_35):
        male_35.max_limits = {"sodium_mg": 2000.0}
        result = get_max_limits(male_35)
        assert result["sodium_mg"] == 2000.0
        assert result["iron_mg"] == compute_upper_limits(male_35)["iron_mg"]

    def test_user_configured_limit_overrides_built_in(self, male_35):
        male_35.max_limits = {"zinc_mg": 25.0}
        assert get_max_limits(male_35)["zinc_mg"] == 25.0

    def test_returns_copy_not_reference(self, male_35):
        male_35.max_limits = {"sodium_mg": 2000.0}
        limits = get_max_limits(male_35)
        limits["sodium_mg"] = 1.0
        assert male_35.max_limits["sodium_mg"] == 2000.0


# ---------------------------------------------------------------------------
# compute_rda — calorie calculation
# ---------------------------------------------------------------------------

class TestCalories:
    def test_calories_increase_with_activity(self):
        base = dict(age=30, sex="male", weight_kg=75.0, height_cm=175.0)
        cal_sed  = compute_rda(UserProfile(**base, activity_level="sedentary"))["calories"][0]
        cal_mod  = compute_rda(UserProfile(**base, activity_level="moderate"))["calories"][0]
        cal_very = compute_rda(UserProfile(**base, activity_level="very_active"))["calories"][0]
        assert cal_sed < cal_mod < cal_very

    def test_calories_reasonable_range(self, male_35):
        cal = compute_rda(male_35)["calories"][0]
        assert 1200 <= cal <= 4500


# ---------------------------------------------------------------------------
# compute_rda — protein
# ---------------------------------------------------------------------------

class TestProtein:
    def test_protein_scales_with_weight(self):
        light = UserProfile(age=30, sex="male", weight_kg=60.0,
                            height_cm=170.0, activity_level="sedentary")
        heavy = UserProfile(age=30, sex="male", weight_kg=100.0,
                            height_cm=170.0, activity_level="sedentary")
        prot_light = compute_rda(light)["protein_g"][0]
        prot_heavy = compute_rda(heavy)["protein_g"][0]
        assert prot_heavy > prot_light

    def test_active_has_higher_protein_per_kg(self):
        sed = UserProfile(age=30, sex="male", weight_kg=80.0,
                          height_cm=175.0, activity_level="sedentary")
        act = UserProfile(age=30, sex="male", weight_kg=80.0,
                          height_cm=175.0, activity_level="active")
        assert compute_rda(act)["protein_g"][0] > compute_rda(sed)["protein_g"][0]

    @pytest.mark.parametrize("activity, young, older", [
        ("sedentary", 0.8, 1.0),
        ("light", 0.8, 1.0),
        ("moderate", 1.0, 1.2),
        ("active", 1.2, 1.5),
        ("very_active", 1.2, 1.5),
    ])
    def test_protein_per_kg_rises_from_65(self, activity, young, older):
        """PROT-AGE: from 65 the daily minimum is 1.0-1.2 g/kg (1.5 active)."""
        def per_kg(age):
            p = UserProfile(age=age, sex="female", weight_kg=60.0,
                            height_cm=163.0, activity_level=activity)
            return compute_rda(p)["protein_g"][0] / 60.0
        assert per_kg(64) == pytest.approx(young)
        assert per_kg(65) == pytest.approx(older)

    def test_protein_unit_is_g(self, male_35):
        assert compute_rda(male_35)["protein_g"][1] == "g"


# ---------------------------------------------------------------------------
# compute_rda — sex-specific values
# ---------------------------------------------------------------------------

class TestSexSpecific:
    def test_iron_higher_for_premenopausal_female(self):
        m = UserProfile(age=30, sex="male",   weight_kg=75, height_cm=175, activity_level="sedentary")
        f = UserProfile(age=30, sex="female", weight_kg=60, height_cm=163, activity_level="sedentary")
        assert compute_rda(f)["iron_mg"][0] > compute_rda(m)["iron_mg"][0]

    def test_iron_same_after_menopause(self):
        f_young = UserProfile(age=30, sex="female", weight_kg=60, height_cm=163, activity_level="sedentary")
        f_old   = UserProfile(age=55, sex="female", weight_kg=60, height_cm=163, activity_level="sedentary")
        m       = UserProfile(age=30, sex="male",   weight_kg=75, height_cm=175, activity_level="sedentary")
        assert compute_rda(f_old)["iron_mg"][0] == pytest.approx(compute_rda(m)["iron_mg"][0])
        assert compute_rda(f_young)["iron_mg"][0] > compute_rda(f_old)["iron_mg"][0]

    def test_potassium_higher_for_male(self):
        m = UserProfile(age=30, sex="male",   weight_kg=75, height_cm=175, activity_level="sedentary")
        f = UserProfile(age=30, sex="female", weight_kg=60, height_cm=163, activity_level="sedentary")
        assert compute_rda(m)["potassium_mg"][0] > compute_rda(f)["potassium_mg"][0]

    def test_other_sex_iron_between_male_and_female(self):
        m = UserProfile(age=30, sex="male",   weight_kg=70, height_cm=170, activity_level="sedentary")
        f = UserProfile(age=30, sex="female", weight_kg=70, height_cm=170, activity_level="sedentary")
        o = UserProfile(age=30, sex="other",  weight_kg=70, height_cm=170, activity_level="sedentary")
        iron_m = compute_rda(m)["iron_mg"][0]
        iron_f = compute_rda(f)["iron_mg"][0]
        iron_o = compute_rda(o)["iron_mg"][0]
        assert iron_m <= iron_o <= iron_f


# ---------------------------------------------------------------------------
# compute_rda — age-specific values
# ---------------------------------------------------------------------------

class TestAgeSpecific:
    def test_vitamin_d_higher_at_70_plus(self):
        young = UserProfile(age=40, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        old   = UserProfile(age=75, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        assert compute_rda(old)["vitamin_d_mcg"][0] > compute_rda(young)["vitamin_d_mcg"][0]

    def test_calcium_higher_for_women_over_50(self):
        young = UserProfile(age=40, sex="female", weight_kg=60, height_cm=163, activity_level="sedentary")
        old   = UserProfile(age=60, sex="female", weight_kg=60, height_cm=163, activity_level="sedentary")
        assert compute_rda(old)["calcium_mg"][0] > compute_rda(young)["calcium_mg"][0]

    def test_calcium_same_for_young_men(self):
        m30 = UserProfile(age=30, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        m60 = UserProfile(age=60, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        # Men only get higher calcium at 70+
        assert compute_rda(m30)["calcium_mg"][0] == pytest.approx(compute_rda(m60)["calcium_mg"][0])

    def test_fiber_decreases_after_50(self):
        young = UserProfile(age=35, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        old   = UserProfile(age=55, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        assert compute_rda(old)["fiber_g"][0] < compute_rda(young)["fiber_g"][0]

    def test_b6_higher_after_50_male(self):
        young = UserProfile(age=35, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        old   = UserProfile(age=60, sex="male", weight_kg=75, height_cm=175, activity_level="sedentary")
        assert compute_rda(old)["b6_mg"][0] > compute_rda(young)["b6_mg"][0]


class TestAgeBoundariesExact:
    """Pins the EXACT age each RDA step-function changes at — added after a
    mutation-testing pass (TESTING-ROADMAP.md item #5) found every one of
    these boundaries survived: existing tests above only compare a "young"
    and "old" profile both well past/before the threshold (e.g. 40 vs. 75),
    which confirms the direction of change but never actually exercises the
    boundary age itself — an off-by-one there (age >= 31 silently becoming
    >= 32, say) would pass every existing test undetected."""

    @staticmethod
    def _profile(age: int, sex: str) -> UserProfile:
        return UserProfile(age=age, sex=sex, weight_kg=70, height_cm=170, activity_level="sedentary")

    @pytest.mark.parametrize("sex,below,at,lo,hi", [
        ("male",   30, 31, 400.0, 420.0),
        ("female", 30, 31, 310.0, 320.0),
        ("other",  30, 31, 355.0, 370.0),
    ])
    def test_magnesium_31_boundary(self, sex, below, at, lo, hi):
        assert compute_rda(self._profile(below, sex))["magnesium_mg"][0] == pytest.approx(lo)
        assert compute_rda(self._profile(at, sex))["magnesium_mg"][0] == pytest.approx(hi)

    @pytest.mark.parametrize("sex,below,at,hi,lo", [
        ("male",   49, 50, 38.0, 30.0),
        ("female", 49, 50, 25.0, 21.0),
        ("other",  49, 50, 31.5, 25.5),
    ])
    def test_fiber_50_boundary(self, sex, below, at, hi, lo):
        assert compute_rda(self._profile(below, sex))["fiber_g"][0] == pytest.approx(hi)
        assert compute_rda(self._profile(at, sex))["fiber_g"][0] == pytest.approx(lo)

    def test_calcium_male_70_boundary(self):
        assert compute_rda(self._profile(69, "male"))["calcium_mg"][0] == pytest.approx(1000.0)
        assert compute_rda(self._profile(70, "male"))["calcium_mg"][0] == pytest.approx(1200.0)

    def test_calcium_female_51_boundary(self):
        assert compute_rda(self._profile(50, "female"))["calcium_mg"][0] == pytest.approx(1000.0)
        assert compute_rda(self._profile(51, "female"))["calcium_mg"][0] == pytest.approx(1200.0)

    def test_calcium_other_60_boundary(self):
        assert compute_rda(self._profile(59, "other"))["calcium_mg"][0] == pytest.approx(1000.0)
        assert compute_rda(self._profile(60, "other"))["calcium_mg"][0] == pytest.approx(1200.0)

    def test_iron_female_51_boundary(self):
        assert compute_rda(self._profile(50, "female"))["iron_mg"][0] == pytest.approx(18.0)
        assert compute_rda(self._profile(51, "female"))["iron_mg"][0] == pytest.approx(8.0)

    def test_iron_other_51_boundary(self):
        assert compute_rda(self._profile(50, "other"))["iron_mg"][0] == pytest.approx(13.0)
        assert compute_rda(self._profile(51, "other"))["iron_mg"][0] == pytest.approx(8.0)


# ---------------------------------------------------------------------------
# compute_rda — sodium limit
# ---------------------------------------------------------------------------

class TestSodiumLimit:
    def test_sodium_limit_2300(self, male_35):
        rda = compute_rda(male_35)
        assert rda["sodium_mg"][0] == pytest.approx(2300.0)
        assert rda["sodium_mg"][1] == "mg"
        assert rda["sodium_mg"][2] == "limit"


class TestOmega3Ala:
    def test_male_1600mg(self, male_35):
        rda = compute_rda(male_35)
        assert rda["omega3_ala_mg"] == (1600.0, "mg", "minimum")

    def test_female_1100mg(self, female_55):
        rda = compute_rda(female_55)
        assert rda["omega3_ala_mg"] == (1100.0, "mg", "minimum")

    def test_no_epa_or_dha_target(self, male_35):
        # No official DRI exists for direct EPA/DHA intake — only ALA has one.
        rda = compute_rda(male_35)
        assert "omega3_epa_mg" not in rda
        assert "omega3_dha_mg" not in rda


class TestOmega6La:
    def test_male_under_51_17g(self, male_35):
        assert compute_rda(male_35)["omega6_la_mg"] == (17000.0, "mg", "minimum")

    def test_female_51_plus_11g(self, female_55):
        assert compute_rda(female_55)["omega6_la_mg"] == (11000.0, "mg", "minimum")


class TestDietAwareIronZinc:
    def test_default_diet_pref_is_all_no_adjustment(self, male_35):
        rda_default = compute_rda(male_35)
        rda_explicit = compute_rda(male_35, diet_pref="all")
        assert rda_default["iron_mg"] == rda_explicit["iron_mg"]

    def test_vegetarian_bumps_iron_and_zinc(self, male_35):
        base = compute_rda(male_35, diet_pref="all")
        veg = compute_rda(male_35, diet_pref="vegetarian")
        assert veg["iron_mg"][0] == pytest.approx(base["iron_mg"][0] * 1.8, rel=1e-6)
        assert veg["zinc_mg"][0] == pytest.approx(base["zinc_mg"][0] * 1.5, rel=1e-6)
        # unit and rda_type are unaffected
        assert veg["iron_mg"][1:] == base["iron_mg"][1:]

    def test_plant_only_matches_vegetarian_multipliers(self, male_35):
        veg = compute_rda(male_35, diet_pref="vegetarian")
        plant = compute_rda(male_35, diet_pref="plant_only")
        assert veg["iron_mg"][0] == plant["iron_mg"][0]
        assert veg["zinc_mg"][0] == plant["zinc_mg"][0]

    def test_other_nutrients_unaffected_by_diet_pref(self, male_35):
        base = compute_rda(male_35, diet_pref="all")
        veg = compute_rda(male_35, diet_pref="vegetarian")
        for key in ("calcium_mg", "vitamin_d_mcg", "protein_g", "calories"):
            assert base[key] == veg[key]

    def test_unknown_diet_pref_falls_back_to_no_adjustment(self, male_35):
        base = compute_rda(male_35, diet_pref="all")
        unknown = compute_rda(male_35, diet_pref="something_bogus")
        assert base["iron_mg"] == unknown["iron_mg"]


# ---------------------------------------------------------------------------
# Unit conversion helpers
# ---------------------------------------------------------------------------

class TestUnitConversions:
    def test_lb_to_kg(self):
        assert lb_to_kg(220.462) == pytest.approx(100.0, rel=1e-4)

    def test_kg_to_lb(self):
        assert kg_to_lb(100.0) == pytest.approx(220.462, rel=1e-4)

    def test_ftin_to_cm_5ft10in(self):
        assert ftin_to_cm(5, 10) == pytest.approx(177.8, rel=1e-3)

    def test_ftin_to_cm_6ft_exactly(self):
        assert ftin_to_cm(6, 0) == pytest.approx(182.88, rel=1e-3)

    def test_cm_to_ftin_roundtrip(self):
        feet, inches = cm_to_ftin(177.8)
        assert feet == 5
        assert inches == pytest.approx(10.0, abs=0.1)

    def test_ftin_cm_roundtrip(self):
        original_cm = 175.0
        feet, inches = cm_to_ftin(original_cm)
        assert ftin_to_cm(feet, inches) == pytest.approx(original_cm, abs=0.1)


# ---------------------------------------------------------------------------
# format_weight / format_height
# ---------------------------------------------------------------------------

class TestFormatters:
    def test_format_weight_kg(self):
        assert format_weight(80.0, "kg") == "80.0 kg"

    def test_format_weight_lb_shows_both(self):
        result = format_weight(80.0, "lb")
        assert "lb" in result
        assert "kg" in result
        assert "176" in result   # 80 kg ≈ 176 lb

    def test_format_height_cm(self):
        assert format_height(178.0, "cm") == "178.0 cm"

    def test_format_height_imperial_shows_both(self):
        result = format_height(177.8, "imperial")
        assert "'" in result or "ft" in result
        assert "cm" in result
        assert "5" in result   # 177.8 cm ≈ 5'10"


# ---------------------------------------------------------------------------
# UserProfile — unit fields default and roundtrip
# ---------------------------------------------------------------------------

class TestUnitFields:
    def test_default_units_are_metric(self):
        p = UserProfile(age=30, sex="male", weight_kg=75, height_cm=175,
                        activity_level="sedentary")
        assert p.weight_unit == "kg"
        assert p.height_unit == "cm"

    def test_unit_fields_saved_and_loaded(self):
        p = UserProfile(age=30, sex="male", weight_kg=75, height_cm=175,
                        activity_level="sedentary", weight_unit="lb",
                        height_unit="imperial", name="UnitTest")
        _profile.save_profile(p)
        loaded = _profile.load_profile("UnitTest")
        assert loaded.weight_unit == "lb"
        assert loaded.height_unit == "imperial"

    def test_old_profile_without_unit_fields_loads_with_defaults(self):
        """Profiles saved before unit fields existed load cleanly with metric defaults."""
        (_profile._PROFILES_DIR / "LegacyTest.json").write_text(
            '{"age":35,"sex":"male","weight_kg":80.0,"height_cm":178.0,'
            '"activity_level":"moderate","name":"LegacyTest"}'
        )
        loaded = _profile.load_profile("LegacyTest")
        assert loaded is not None
        assert loaded.weight_unit == "kg"
        assert loaded.height_unit == "cm"


class TestProfileMutationGaps20261014:
    """Exact boundaries and every sex branch of the water, linoleic acid and
    GL-target code added since profile.py's 2026-09-10 mutation run."""

    @staticmethod
    def _p(sex="male", age=40, ref="iom"):
        return UserProfile(name="p", age=age, sex=sex, weight_kg=70, height_cm=170,
                           activity_level="moderate", water_reference=ref)

    @pytest.mark.parametrize("sex, age, grams", [
        ("male", 50, 17000.0), ("male", 51, 14000.0),
        ("female", 50, 12000.0), ("female", 51, 11000.0),
        ("other", 50, 14500.0), ("other", 51, 12500.0),
    ])
    def test_omega6_la_at_the_age_51_boundary(self, sex, age, grams):
        assert compute_rda(self._p(sex, age))["omega6_la_mg"] == (grams, "mg", "minimum")

    @pytest.mark.parametrize("ref, sex, total, drinks", [
        ("iom", "male", 3700.0, 3000.0), ("iom", "female", 2700.0, 2200.0),
        ("iom", "other", 3200.0, 2600.0),
        ("efsa", "male", 2500.0, 2000.0), ("efsa", "female", 2000.0, 1600.0),
        ("efsa", "other", 2250.0, 1800.0),
    ])
    def test_water_goals_every_reference_and_sex(self, ref, sex, total, drinks):
        rda = compute_rda(self._p(sex, ref=ref))
        assert rda["water_g"] == (total, "g", "goal")
        assert rda["water_drinks_g"][0] == drinks

    @pytest.mark.parametrize("sex, age, floor", [
        ("male", 64, None), ("male", 65, 2000.0),
        ("female", 64, None), ("female", 65, 1600.0),
        ("other", 64, None), ("other", 65, 1800.0),
    ])
    def test_drinks_floor_at_65_for_every_sex(self, sex, age, floor):
        assert _profile.drinks_floor(self._p(sex, age)) == floor

    @pytest.mark.parametrize("raw, expected", [
        (30, 30.0), ("45.5", 45.5), (0.5, 0.5),
        (0, None), (-5, None), ("abc", None), (None, None), ("", None),
    ])
    def test_positive_or_none(self, raw, expected):
        assert _profile._positive_or_none(raw) == expected

    def test_load_reads_gl_target_and_rejects_an_unknown_water_reference(self, tmp_path, monkeypatch):
        monkeypatch.setattr(_profile, "_PROFILES_DIR", tmp_path)
        base = {"age": 40, "sex": "male", "weight_kg": 70, "height_cm": 170, "activity_level": "moderate"}
        (tmp_path / "a.json").write_text(json.dumps({**base, "gl_day_target": "60",
                                                     "water_reference": "efsa"}))
        (tmp_path / "b.json").write_text(json.dumps({**base, "gl_day_target": 0,
                                                     "water_reference": "who"}))
        a, b = _profile.load_profile("a"), _profile.load_profile("b")
        assert (a.gl_day_target, a.water_reference) == (60.0, "efsa")
        assert (b.gl_day_target, b.water_reference) == (None, "iom")

    def test_water_references_name_both_sources(self):
        assert set(_profile.WATER_REFERENCES) == {"iom", "efsa"}


class TestWaterBandMutationGaps20261014:
    """ideal_body_weight_kg() / nice_water_band() edges, and load_profile()
    reading back every stored field (2026-10-14 mutation run)."""

    @staticmethod
    def _p(sex="male", weight=70.0, height=170.0):
        return UserProfile(name="p", age=40, sex=sex, weight_kg=weight, height_cm=height,
                           activity_level="moderate")

    @pytest.mark.parametrize("sex, base", [("male", 50.0), ("female", 45.5), ("other", 47.75)])
    def test_ideal_weight_base_at_exactly_five_feet(self, sex, base):
        assert _profile.ideal_body_weight_kg(self._p(sex, height=152.4)) == pytest.approx(base)

    def test_ideal_weight_adds_2_3_kg_per_inch(self):
        assert _profile.ideal_body_weight_kg(self._p(height=180.0)) == pytest.approx(
            50.0 + 2.3 * (180.0 / 2.54 - 60.0))

    def test_ideal_weight_under_five_feet_is_just_the_base(self):
        assert _profile.ideal_body_weight_kg(self._p("female", height=150.0)) == pytest.approx(45.5)

    @pytest.mark.parametrize("height, expected", [(0.0, None), (-5.0, None), (0.5, 50.0)])
    def test_ideal_weight_height_guard(self, height, expected):
        assert _profile.ideal_body_weight_kg(self._p(height=height)) == expected

    def test_nice_band_swaps_to_ideal_weight_at_exactly_bmi_30(self):
        band = _profile.nice_water_band(self._p(weight=120.0, height=200.0))   # BMI 30.0
        ibw = 50.0 + 2.3 * (200.0 / 2.54 - 60.0)
        assert band["ideal_weight"] is True
        assert band["weight_kg"] == pytest.approx(ibw)
        assert (band["low"], band["high"]) == (pytest.approx(ibw * 25), pytest.approx(ibw * 30))

    def test_nice_band_just_under_bmi_30_uses_actual_weight(self):
        band = _profile.nice_water_band(self._p(weight=119.0, height=200.0))
        assert (band["ideal_weight"], band["weight_kg"]) == (False, 119.0)

    @pytest.mark.parametrize("weight", [0.0, -5.0])
    def test_nice_band_needs_a_weight(self, weight):
        assert _profile.nice_water_band(self._p(weight=weight)) is None

    def test_nice_band_light_weight_still_banded(self):
        band = _profile.nice_water_band(self._p(weight=0.5, height=0.0))
        assert (band["low"], band["high"]) == (12.5, 15.0)

    def test_load_reads_back_every_stored_field(self, tmp_path, monkeypatch):
        monkeypatch.setattr(_profile, "_PROFILES_DIR", tmp_path)
        p = UserProfile(name="Pat", age=70, sex="female", weight_kg=60, height_cm=160,
                        activity_level="light", use_oxalate_data=True, glucose_tolerance="impaired",
                        optimal_targets={"vitamin_d_mcg": 25.0}, max_limits={"sodium_mg": 1500.0})
        _profile.save_profile(p)
        q = _profile.load_profile("Pat")
        assert (q.name, q.use_oxalate_data, q.glucose_tolerance, q.optimal_targets, q.max_limits) == (
            "Pat", True, "impaired", {"vitamin_d_mcg": 25.0}, {"sodium_mg": 1500.0})

    def test_load_defaults_for_a_minimal_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(_profile, "_PROFILES_DIR", tmp_path)
        (tmp_path / "old.json").write_text(json.dumps(
            {"age": 40, "sex": "male", "weight_kg": 70, "height_cm": 170, "activity_level": "moderate"}))
        q = _profile.load_profile("old")
        assert (q.name, q.use_oxalate_data, q.glucose_tolerance, q.optimal_targets, q.max_limits) == (
            "old", False, "", {}, {})


# ---------------------------------------------------------------------------
# Every target at once, against the published reference values
# (mutation round 2026-12-02: single targets such as male thiamin 1.2 -> 2.2,
# female zinc 8 -> 9, a renamed "folate_mcg" key, or any unit, could change
# with no test failing; these pin the whole table).
# ---------------------------------------------------------------------------

# National Academies DRIs for ages 31-50 (RDA or AI), sodium's CDRR limit,
# IOM water. "other": the midpoint, except thiamin, riboflavin and niacin,
# which take the female value (manual, Recommended Dietary Allowances, *).
_MIN = "minimum"
_DRI_31_50 = {
    "male": {
        "carbs_g": (130.0, "g", _MIN), "fiber_g": (38.0, "g", _MIN),
        "sodium_mg": (2300.0, "mg", "limit"), "water_g": (3700.0, "g", "goal"),
        "water_drinks_g": (3000.0, "g", "goal"),
        "omega3_ala_mg": (1600.0, "mg", _MIN), "omega6_la_mg": (17000.0, "mg", _MIN),
        "calcium_mg": (1000.0, "mg", _MIN), "iron_mg": (8.0, "mg", _MIN),
        "magnesium_mg": (420.0, "mg", _MIN), "phosphorus_mg": (700.0, "mg", _MIN),
        "potassium_mg": (3400.0, "mg", _MIN), "zinc_mg": (11.0, "mg", _MIN),
        "iodine_mcg": (150.0, "mcg", _MIN), "selenium_mcg": (55.0, "mcg", _MIN),
        "vitamin_a_mcg": (900.0, "mcg", _MIN), "vitamin_c_mg": (90.0, "mg", _MIN),
        "vitamin_d_mcg": (15.0, "mcg", _MIN), "vitamin_e_mg": (15.0, "mg", _MIN),
        "vitamin_k_mcg": (120.0, "mcg", _MIN), "thiamin_mg": (1.2, "mg", _MIN),
        "riboflavin_mg": (1.3, "mg", _MIN), "niacin_mg": (16.0, "mg", _MIN),
        "b6_mg": (1.3, "mg", _MIN), "folate_mcg": (400.0, "mcg", _MIN),
        "b12_mcg": (2.4, "mcg", _MIN), "choline_mg": (550.0, "mg", _MIN),
    },
    "female": {
        "carbs_g": (130.0, "g", _MIN), "fiber_g": (25.0, "g", _MIN),
        "sodium_mg": (2300.0, "mg", "limit"), "water_g": (2700.0, "g", "goal"),
        "water_drinks_g": (2200.0, "g", "goal"),
        "omega3_ala_mg": (1100.0, "mg", _MIN), "omega6_la_mg": (12000.0, "mg", _MIN),
        "calcium_mg": (1000.0, "mg", _MIN), "iron_mg": (18.0, "mg", _MIN),
        "magnesium_mg": (320.0, "mg", _MIN), "phosphorus_mg": (700.0, "mg", _MIN),
        "potassium_mg": (2600.0, "mg", _MIN), "zinc_mg": (8.0, "mg", _MIN),
        "iodine_mcg": (150.0, "mcg", _MIN), "selenium_mcg": (55.0, "mcg", _MIN),
        "vitamin_a_mcg": (700.0, "mcg", _MIN), "vitamin_c_mg": (75.0, "mg", _MIN),
        "vitamin_d_mcg": (15.0, "mcg", _MIN), "vitamin_e_mg": (15.0, "mg", _MIN),
        "vitamin_k_mcg": (90.0, "mcg", _MIN), "thiamin_mg": (1.1, "mg", _MIN),
        "riboflavin_mg": (1.1, "mg", _MIN), "niacin_mg": (14.0, "mg", _MIN),
        "b6_mg": (1.3, "mg", _MIN), "folate_mcg": (400.0, "mcg", _MIN),
        "b12_mcg": (2.4, "mcg", _MIN), "choline_mg": (425.0, "mg", _MIN),
    },
}
_FEMALE_VALUE_FOR_OTHER = {"thiamin_mg", "riboflavin_mg", "niacin_mg"}


def _dri_other() -> dict:
    out = {}
    for key, (m, unit, kind) in _DRI_31_50["male"].items():
        f = _DRI_31_50["female"][key][0]
        out[key] = (f if key in _FEMALE_VALUE_FOR_OTHER else (m + f) / 2, unit, kind)
    return out


class TestEveryTargetAgainstTheDris:
    @pytest.mark.parametrize("sex", ["male", "female", "other"])
    def test_every_target_value_unit_and_kind(self, sex):
        p = UserProfile(age=40, sex=sex, weight_kg=70.0, height_cm=170.0, activity_level="sedentary")
        rda = compute_rda(p)
        expected = _dri_other() if sex == "other" else _DRI_31_50[sex]
        # Protein 0.8 g/kg x 70 kg; calories from BMR x 1.2 (sedentary).
        expected = {**expected, "protein_g": (56.0, "g", _MIN),
                    "calories": (float(round(bmr(p) * 1.2)), "kcal", "target")}
        assert rda == expected

    def test_protein_target_is_rounded_to_one_decimal(self):
        p = UserProfile(age=40, sex="male", weight_kg=70.33, height_cm=170.0, activity_level="sedentary")
        assert compute_rda(p)["protein_g"][0] == 56.3  # 0.8 x 70.33 = 56.264


class TestBoundariesMutationRound20261202:
    """Survivors of the 2026-12-02 mutation round once the whole table was
    pinned: vitamin D's step at exactly 70, B6's at exactly 51 (and its 51+
    values), and zinc's rounding on a plant-based diet."""

    @staticmethod
    def _rda(age: int, sex: str, diet: str = "all") -> dict:
        p = UserProfile(age=age, sex=sex, weight_kg=70, height_cm=170, activity_level="sedentary")
        return compute_rda(p, diet_pref=diet)

    @pytest.mark.parametrize("sex", ["male", "female"])
    def test_vitamin_d_rises_to_20_at_exactly_70(self, sex):
        assert (self._rda(69, sex)["vitamin_d_mcg"][0], self._rda(70, sex)["vitamin_d_mcg"][0]) == (15.0, 20.0)

    @pytest.mark.parametrize("sex, at_51", [("male", 1.7), ("female", 1.5)])
    def test_b6_rises_at_exactly_51(self, sex, at_51):
        assert (self._rda(50, sex)["b6_mg"][0], self._rda(51, sex)["b6_mg"][0]) == (1.3, at_51)

    def test_plant_based_zinc_is_rounded_to_one_decimal(self):
        assert self._rda(40, "other", "plant_only")["zinc_mg"][0] == 14.2  # 9.5 x 1.5 = 14.25
