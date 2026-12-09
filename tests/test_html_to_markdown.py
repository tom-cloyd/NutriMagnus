"""numa_app/services/html_to_markdown.py: a printout's HTML as Markdown."""
from numa_app.services.html_to_markdown import html_to_markdown


def test_headings_paragraphs_and_inline_markup() -> None:
    html = ("<html><head><title>x</title><style>h1{}</style></head><body>"
            "<div class='no-print'><button>Print</button></div>"
            "<h1>Bean   Soup</h1><p class='meta'>#3 / 2 servings</p>"
            "<p><strong>DCP: 12&thinsp;g</strong><br>Complete <em>protein</em></p></body></html>")
    assert html_to_markdown(html) == (
        "# Bean Soup\n\n#3 / 2 servings\n\n**DCP: 12 g**  \nComplete *protein*\n")


def test_tables_become_pipe_tables() -> None:
    html = ("<table><thead><tr><th>#</th><th>Food</th></tr></thead><tbody>"
            "<tr><td>1</td><td>* Mexican coffee | Tom's</td></tr></tbody></table>")
    assert html_to_markdown(html) == (
        "| # | Food |\n|---|---|\n| 1 | \\* Mexican coffee \\| Tom's |\n")


def test_pre_wrap_text_keeps_its_lines_and_paragraphs() -> None:
    html = '<div style="white-space:pre-wrap">1. Soak the beans.\n2. Boil them.\n\n- Serve hot.</div>'
    assert html_to_markdown(html) == "1\\. Soak the beans.  \n2\\. Boil them.\n\n\\- Serve hot.\n"
