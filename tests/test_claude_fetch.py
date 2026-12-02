"""
tests/test_claude_fetch.py — coverage for numa_app/services/claude_fetch.py,
the prompt-building and response-parsing logic behind the web app's
Food Cache -> "Fetch missing data from Claude AI" / "Import Claude response"
workflow. Previously untested despite being pure, easily-testable logic with
real arithmetic (the per-serving-to-per-100g conversion).
"""
import db as _db
from numa_app.services import claude_fetch as _cf


class TestBuildPrompt:
    def test_includes_food_count_and_names(self):
        prompt = _cf.build_prompt([(123, "Chicken breast"), (None, "Homemade granola")])
        assert "2 food(s)" in prompt
        assert "123  Chicken breast" in prompt
        assert "(no FDC ID)  Homemade granola" in prompt

    def test_empty_selection(self):
        prompt = _cf.build_prompt([])
        assert "0 food(s)" in prompt

    def test_strips_starter_food_marker(self):
        prompt = _cf.build_prompt([(123, "* Chicken breast")])
        assert "123  Chicken breast" in prompt
        assert "* Chicken breast" not in prompt

    def test_tells_claude_to_copy_ids_exactly_even_negative(self):
        prompt = _cf.build_prompt([(-12, "Scarlet runner beans, cooked")])
        assert "-12  Scarlet runner beans, cooked" in prompt
        assert "7b. fdc_id: copy the number" in prompt
        assert "including any minus sign" in prompt

    def test_strips_starter_food_marker_missing_space(self):
        prompt = _cf.build_prompt([(123, "*Chicken breast")])
        assert "123  Chicken breast" in prompt
        assert "*Chicken breast" not in prompt


class TestParseResponse:
    def test_fenced_json_block_parsed(self):
        text = '''Here you go:
```json
{"name": "Chicken breast", "fdc_id": 171477, "protein_g": 31.0}
```
'''
        blocks, curator_text, warnings = _cf.parse_response(text)
        assert len(blocks) == 1
        assert blocks[0]["name"] == "Chicken breast"
        assert warnings == []

    def test_multiple_fenced_blocks(self):
        text = (
            '```json\n{"name": "A", "fdc_id": 1, "protein_g": 1}\n```\n'
            '```json\n{"name": "B", "fdc_id": 2, "protein_g": 2}\n```'
        )
        blocks, _curator, warnings = _cf.parse_response(text)
        assert [b["name"] for b in blocks] == ["A", "B"]
        assert warnings == []

    def test_malformed_json_in_fence_produces_warning_not_crash(self):
        text = '```json\n{"name": "Bad", "fdc_id": }\n```'
        blocks, _curator, warnings = _cf.parse_response(text)
        assert blocks == []
        assert any("JSON parse error" in w for w in warnings)

    def test_curator_text_extracted_around_json(self):
        text = (
            "Note: I used SR Legacy data throughout.\n"
            '```json\n{"name": "A", "fdc_id": 1, "protein_g": 1}\n```\n'
            "Let me know if you need more foods."
        )
        _blocks, curator_text, _warnings = _cf.parse_response(text)
        assert "SR Legacy" in curator_text
        assert "more foods" in curator_text

    def test_json_array_leaves_no_punctuation_as_curator_text(self):
        """A reply listing its foods as a JSON array used to leave the commas
        between them behind as every imported food's curator notes."""
        text = ('```json\n[\n  {"name": "A", "fdc_id": 1, "protein_g": 1},\n'
                '  {"name": "B", "fdc_id": 2, "protein_g": 2},\n'
                '  {"name": "C", "fdc_id": 3, "protein_g": 3}\n]\n```')
        blocks, curator_text, _warnings = _cf.parse_response(text)
        assert [b["fdc_id"] for b in blocks] == [1, 2, 3]
        assert curator_text is None

        _blocks, curator_text, _warnings = _cf.parse_response("Real note.\n" + text)
        assert curator_text == "Real note."

    def test_bare_json_fallback_when_no_fenced_blocks(self):
        """Claude sometimes replies without ```json fences — the brace-matching
        fallback must still find well-formed objects that include fdc_id."""
        text = 'Here is the data: {"name": "Chicken breast", "fdc_id": 171477, "protein_g": 31.0} — done.'
        blocks, _curator, warnings = _cf.parse_response(text)
        assert len(blocks) == 1
        assert blocks[0]["fdc_id"] == 171477
        assert any("No fenced JSON" in w for w in warnings)

    def test_bare_json_without_fdc_id_is_ignored(self):
        """The bare-object fallback requires 'fdc_id' as a signal that this is
        really a food block, not incidental JSON-looking text in the reply."""
        text = 'Some prose with a {"note": "not a food block"} aside.'
        blocks, _curator, _warnings = _cf.parse_response(text)
        assert blocks == []

    def test_bare_json_without_fdc_id_but_with_nutrients_is_found(self):
        """A food block whose fdc_id Claude left out is still a food block."""
        text = 'Here: {"name": "Scarlet runner beans", "protein_g": 7.0} — done.'
        blocks, _curator, _warnings = _cf.parse_response(text)
        assert [b["name"] for b in blocks] == ["Scarlet runner beans"]

    def test_no_json_at_all(self):
        blocks, curator_text, warnings = _cf.parse_response("Sorry, I don't have data for that food.")
        assert blocks == []
        assert curator_text is None
        assert any("No fenced JSON" in w for w in warnings)


class TestValidateBlock:
    def test_valid_block_passes(self):
        block = {"name": "Chicken breast", "fdc_id": 171477, "fdc_type": "SR Legacy",
                  "protein_g": 31.0, "aa_leucine_g": 2.4}
        result, warnings = _cf.validate_block(block, 1)
        assert result["name"] == "Chicken breast"
        assert result["fdc_id"] == 171477
        assert result["nutrients"] == {"protein_g": 31.0, "aa_leucine_g": 2.4}
        assert warnings == []

    def test_missing_name_skipped(self):
        result, warnings = _cf.validate_block({"fdc_id": 1, "protein_g": 1}, 1)
        assert result is None
        assert any("missing 'name'" in w for w in warnings)

    def test_missing_fdc_id_kept_for_the_review_to_resolve(self):
        """Not skipped: resolve_missing_ids() finds the food it belongs to."""
        result, warnings = _cf.validate_block({"name": "X", "fdc_id": None, "protein_g": 1}, 1)
        assert result["fdc_id"] is None
        assert result["nutrients"] == {"protein_g": 1.0}
        assert warnings == []

    def test_string_fdc_id_coerced_to_int(self):
        result, warnings = _cf.validate_block({"name": "X", "fdc_id": "171477", "protein_g": 1}, 1)
        assert result["fdc_id"] == 171477
        assert warnings == []

    def test_non_numeric_string_fdc_id_treated_as_missing(self):
        result, _ = _cf.validate_block({"name": "X", "fdc_id": "not-a-number", "protein_g": 1}, 1)
        assert result["fdc_id"] is None

    def test_invalid_fdc_type_falls_back_to_user_drafted(self):
        result, warnings = _cf.validate_block(
            {"name": "X", "fdc_id": 1, "fdc_type": "Not A Real Type", "protein_g": 1}, 1
        )
        assert result["fdc_type"] == "User Drafted"
        assert any("unknown fdc_type" in w for w in warnings)

    def test_unrecognized_keys_stripped_and_reported(self):
        result, warnings = _cf.validate_block(
            {"name": "X", "fdc_id": 1, "protein_g": 1, "made_up_field": 42}, 1
        )
        assert "made_up_field" not in result["nutrients"]
        assert any("made_up_field" in w for w in warnings)

    def test_non_numeric_nutrient_value_skipped(self):
        result, warnings = _cf.validate_block(
            {"name": "X", "fdc_id": 1, "protein_g": "a lot"}, 1
        )
        assert "protein_g" not in result["nutrients"]
        assert any("non-numeric" in w for w in warnings)

    def test_per_serving_conversion_arithmetic(self):
        """Computational validation: a 28g-serving label (120 cal, 3g protein)
        must scale to per-100g by the documented factor 100/serving_size_g."""
        block = {
            "name": "Protein bar", "fdc_id": 1, "fdc_type": "Branded",
            "serving_size_g": 28, "nutrition_per_serving": {"calories": 120, "protein_g": 3},
        }
        result, warnings = _cf.validate_block(block, 1)
        factor = 100 / 28
        assert result["nutrients"]["calories"] == 120 * factor
        assert result["nutrients"]["protein_g"] == 3 * factor
        assert "Converted from per-28g label values" in result["confidence_note"]
        assert warnings == []

    def test_per_serving_without_valid_serving_size_is_skipped(self):
        block = {
            "name": "Protein bar", "fdc_id": 1,
            "nutrition_per_serving": {"protein_g": 3},
        }
        result, warnings = _cf.validate_block(block, 1)
        assert result["nutrients"] == {}
        assert any("without a valid 'serving_size_g'" in w for w in warnings)


class TestValidateAll:
    def test_aggregates_valid_foods_and_warnings_across_blocks(self):
        blocks = [
            {"name": "Good food", "fdc_id": 1, "protein_g": 10},
            {"fdc_id": 2, "protein_g": 5},  # missing name
        ]
        valid, warnings = _cf.validate_all(blocks)
        assert len(valid) == 1
        assert valid[0]["name"] == "Good food"
        assert any("missing 'name'" in w for w in warnings)


class TestBuildNotes:
    def test_combines_source_and_confidence(self):
        note = _cf.build_notes({"source": "USDA FDC 1", "confidence_note": "measured"})
        assert note == "Source: USDA FDC 1  |  Confidence: measured"

    def test_none_when_neither_present(self):
        assert _cf.build_notes({}) is None

    def test_source_only(self):
        assert _cf.build_notes({"source": "USDA FDC 1"}) == "Source: USDA FDC 1"


class TestImportFoods:
    def test_writes_validated_foods_to_cache(self):
        valid = [{
            "name": "Chicken breast", "fdc_id": 171477, "fdc_type": "SR Legacy",
            "source": "USDA FDC 171477", "confidence_note": "measured",
            "nutrients": {"protein_g": 31.0},
        }]
        with _db.get_db() as conn:
            _cf.import_foods(conn, valid, curator_text="Used SR Legacy throughout.")
        with _db.get_db() as conn:
            cached = _db.get_cached_food(conn, 171477)
        assert cached["name"] == "Chicken breast"
        assert cached["curator_notes"] == "Used SR Legacy throughout."
        assert "Source: USDA FDC 171477" in cached["notes"]


class TestGiDiaas:
    """The opt-in GI/DIAAS request: asked for per food in the prompt, read
    from the reply's JSON, and saved to food_annotations (blanks only)."""

    def test_prompt_asks_only_when_requested(self):
        plain = _cf.build_prompt([(1, "Potato")], {1: (["aa_lysine_g"], [])})
        assert '"gi"' not in plain and "also wanted" not in plain
        asked = _cf.build_prompt([(1, "Potato"), (2, "Rice")],
                                 {1: (["aa_lysine_g"], []), 2: ([], [])},
                                 {1: ["gi", "diaas"], 2: ["gi"]})
        assert "10. Where a food's entry" in asked
        assert "also wanted: gi, diaas (rule 10)" in asked
        assert "also wanted: gi (rule 10)" in asked
        assert "no nutrient keys" in asked

    def _block(self, **kw):
        return {"name": "Potato", "fdc_id": 170115, "fdc_type": "SR Legacy", **kw}

    def test_validate_reads_estimates_as_metadata_not_nutrients(self):
        food, warnings = _cf.validate_block(
            self._block(gi=78, gi_source="Atkinson 2021", diaas=0.85, diaas_source="calc"), 1)
        assert (food["gi"], food["diaas"]) == (78.0, 0.85)
        assert food["gi_source"] == "Atkinson 2021"
        assert "gi" not in food["nutrients"]
        assert warnings == []

    def test_validate_diaas_percentage_is_converted(self):
        food, warnings = _cf.validate_block(self._block(diaas=85), 1)
        assert food["diaas"] == 0.85
        assert any("percentage" in w for w in warnings)

    def test_validate_out_of_range_and_non_numeric_skipped(self):
        food, warnings = _cf.validate_block(self._block(gi=500, diaas="high"), 1)
        assert food["gi"] is None and food["diaas"] is None
        assert len(warnings) == 2

    def _food(self, **kw):
        food, _ = _cf.validate_block(self._block(protein_g=2.0, **kw), 1)
        return food

    def test_import_saves_annotation_and_keeps_existing_values(self):
        with _db.get_db() as conn:
            _cf.import_foods(conn, [self._food(gi=78, gi_source="Atkinson 2021", diaas=0.85,
                                               diaas_source="calc")], None)
        with _db.get_db() as conn:
            ann = _db.get_food_annotation(conn, 170115)
            assert (ann["gi_estimate"], ann["gi_source"], ann["diaas_estimate"]) == (78.0, "Atkinson 2021", 0.85)
            assert ann["diaas_source"] == "calc"
            assert "DIAAS source" not in (_db.get_cached_food(conn, 170115)["notes"] or "")
            second = [self._food(gi=60, diaas=0.5)]
            assert _cf.plan_import(conn, second)[0]["ann_keep"] == ["gi", "diaas"]
            _cf.import_foods(conn, second, None)
        with _db.get_db() as conn:
            ann = _db.get_food_annotation(conn, 170115)
            assert (ann["gi_estimate"], ann["diaas_estimate"]) == (78.0, 0.85)
            _cf.import_foods(conn, second, None, overwrite=True)
        with _db.get_db() as conn:
            ann = _db.get_food_annotation(conn, 170115)
            assert (ann["gi_estimate"], ann["diaas_estimate"]) == (60.0, 0.5)
            assert (ann["gi_source"], ann["diaas_source"]) == ("Claude AI reply", "Claude AI reply")


def test_build_prompt_replace_asks_to_check_every_key_listed() -> None:
    """replace=True (Edit page's "Every value") words the request as a check of
    the figures the app has, not a fill of missing ones."""
    text = _cf.build_prompt([(1, "Dark chocolate")], {1: (["aa_lysine_g"], [])}, replace=True)
    assert "may be wrong or estimated" in text
    assert "specific missing nutrient values" not in text
    assert "provide only: aa_lysine_g" in text


class TestResolveMissingIds:
    """A reply block with no usable fdc_id: matched to the likeliest cached
    food, or imported as a new custom food; the review table can override."""

    def _add(self, conn, fdc_id, name, nutrients=None, drafted=True):
        _db.cache_food(conn, fdc_id=fdc_id, name=name, data_type="User Drafted" if drafted else "SR Legacy",
                       brand=None, serving_size=None, serving_unit=None,
                       nutrients=nutrients or {}, user_drafted=drafted)

    def _food(self, name):
        food, _ = _cf.validate_block({"name": name, "fdc_id": None, "protein_g": 7.8}, 1)
        return food

    def test_exact_name_match_is_chosen(self):
        with _db.get_db() as conn:
            self._add(conn, -12, "Scarlet runner beans")
            valid = [self._food("scarlet runner beans")]
            _cf.resolve_missing_ids(conn, valid)
        assert valid[0]["fdc_id"] == -12 and valid[0]["id_choice"] == -12

    def test_longer_reply_name_matches_the_custom_food(self):
        """The real case: Claude's fuller name still holds every distinctive
        word of the food's name ("cooked" is too general to count)."""
        with _db.get_db() as conn:
            self._add(conn, -12, "Scarlet runner beans, cooked")
            self._add(conn, 170, "Beans, kidney, mature seeds, cooked", {"protein_g": 8.7}, drafted=False)
            valid = [self._food("Scarlet runner beans (Phaseolus coccineus), mature seeds, "
                                "soaked, boiled, drained, without salt")]
            _cf.resolve_missing_ids(conn, valid)
        assert valid[0]["fdc_id"] == -12
        assert [c["fdc_id"] for c in valid[0]["id_choices"]] == [-12, 170]

    def test_no_match_means_a_new_custom_food(self):
        with _db.get_db() as conn:
            self._add(conn, -12, "Chicken breast")
            valid = [self._food("Scarlet runner beans")]
            _cf.resolve_missing_ids(conn, valid)
            assert valid[0]["id_choice"] == "new" and valid[0]["fdc_id"] is None
            _cf.import_foods(conn, valid, None)
            new_id = valid[0]["fdc_id"]
            row = _db.get_cached_food(conn, new_id)
        assert _db.is_custom_food_id(new_id)
        assert row["name"] == "Scarlet runner beans" and row["user_drafted"] == 1

    def test_users_choice_wins_but_only_among_the_candidates(self):
        with _db.get_db() as conn:
            self._add(conn, -12, "Scarlet runner beans")
            self._add(conn, -13, "Chicken breast")
            valid = [self._food("Scarlet runner beans")]
            _cf.resolve_missing_ids(conn, valid, {0: "new"})
            assert valid[0]["id_choice"] == "new"
            valid = [self._food("Scarlet runner beans")]
            _cf.resolve_missing_ids(conn, valid, {0: "-13"})   # not a candidate: ignored
        assert valid[0]["fdc_id"] == -12
