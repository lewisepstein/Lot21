"""In-app User Guide: three pages behind the login, linked from the sidebar."""
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates"
SECTIONS = ("categories", "generate", "configurate")


def _render(section):
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    return env.get_template("user_guide.htm").render(section=section)


@pytest.mark.parametrize("section", SECTIONS)
def test_guide_page_renders_with_its_menu_item_active(section):
    html = _render(section)
    assert f"User Guide: {section.capitalize()}" in html
    assert "Troubleshooting" in html and "Best practices" in html
    # the sidebar has the three guide links, and only this page's is active
    for other in SECTIONS:
        link = f'<a href="/user/guide/{other}" class="menu-item {"active" if other == section else ""}">'
        assert link in html, other


def test_each_guide_page_has_its_own_content():
    assert "Generate Content" in _render("categories")
    assert "Create a new image of" in _render("generate")
    assert "Standing Instructions" in _render("configurate")


def test_in_page_links_point_at_sections_that_exist():
    import re

    pages = {s: _render(s) for s in SECTIONS}
    for html in pages.values():
        for section, anchor in re.findall(r'href="/user/guide/(\w+)#([\w-]+)"', html):
            assert f'id="{anchor}"' in pages[section], anchor
    for section, html in pages.items():
        for anchor in re.findall(r'<a href="#([\w-]+)"', html):
            assert f'id="{anchor}"' in html, (section, anchor)


async def test_guide_needs_a_login(client):
    for path in ("/user/guide", "/user/guide/generate"):
        r = await client.get(path, follow_redirects=False)
        assert r.status_code in (302, 303, 307), path
        assert r.headers["location"].startswith("/"), path
