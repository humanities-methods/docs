"""Tests for the HML short URL generator.

The JSON files in tests/fixtures/ are real Manifold API responses for issue 1,
saved on 2026-09-30:

- journals.json: GET /api/v1/journals?filter[slug]=hml (trimmed to id/slug/title)
- journal_issues.json: GET /api/v1/journals/{id}/relationships/journal_issues?page[size]=100
- project_issue_1.json: GET /api/v1/projects/{id}?include=texts,textCategories
  (trimmed to the texts and categories; user records removed)

project_issue_2.json is the same request for issue 2, saved on 2026-12-14
and trimmed the same way. Its only text, a call for papers, has no category.

No test touches the network. Tests that need Manifold use the `manifold`
fixture, which answers shorten.py's requests from those files, and any other
attempt to reach the network fails the test.
"""

import argparse
import copy
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest
import requests

import shorten

FIXTURES = Path(__file__).parent / "fixtures"

API = "https://cuny.manifoldapp.org/api/v1"
HML_JOURNAL_ID = "3d645582-2b7d-4ff6-8c63-e72872e86961"
ISSUE_1_PROJECT_ID = "3691fe2b-8a51-4d25-880e-14997c4074e0"
ISSUE_1_TARGET = (
    "https://cuny.manifoldapp.org/projects/humanities-methods-in-librarianship-no-1"
)
ISSUE_2_PROJECT_ID = "issue-2-project"
METADATA_ID = "306e4de4-0664-46fd-beba-b05ce6989a41"
METADATA_TITLE = "Metadata as Care: Cultivating Meaningful Access in Digital Archives"
METADATA_TARGET = (
    "https://cuny.manifoldapp.org/read/"
    "metadata-as-care-cultivating-meaningful-access-in-digital-archives"
    "-ad5fe943-33ae-40e7-96f5-82695273d06f"
)
OLD_METADATA_TARGET = "https://cuny.manifoldapp.org/read/metadata-as-care-old-slug"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def issue_1():
    return {
        "number": 1,
        "project_id": ISSUE_1_PROJECT_ID,
        "project_slug": "humanities-methods-in-librarianship-no-1",
        "title": "Humanities Methods in Librarianship, no. 1",
    }


def issue_2():
    return {
        "number": 2,
        "project_id": ISSUE_2_PROJECT_ID,
        "project_slug": "humanities-methods-in-librarianship-no-2",
        "title": "Humanities Methods in Librarianship, no. 2",
    }


def issue_1_texts():
    return shorten.parse_texts(load_fixture("project_issue_1.json"))


# Rows as they appear in links.csv. Pass keyword arguments to change a field,
# e.g. metadata_row(path="1/care").


def issue_row(**changes):
    row = {
        "path": "1",
        "kind": "issue",
        "manifold_id": ISSUE_1_PROJECT_ID,
        "category": "",
        "title": "Humanities Methods in Librarianship, no. 1",
        "subtitle": "",
        "target": ISSUE_1_TARGET,
    }
    return row | changes


def metadata_row(**changes):
    row = {
        "path": "1/metadata-as-care",
        "kind": "text",
        "manifold_id": METADATA_ID,
        "category": "Peer Reviewed",
        "title": METADATA_TITLE,
        "subtitle": "Lisa M. Longenecker",
        "target": METADATA_TARGET,
    }
    return row | changes


# A stand-in for Manifold, at the network boundary


def manifold_response(url, status, body):
    """A real requests.Response, as requests.get would return it."""
    response = requests.Response()
    response.url = url
    response.status_code = status
    response.encoding = "utf-8"
    response._content = json.dumps(body).encode("utf-8")
    return response


class FakeManifold:
    """Answers the exact URLs shorten.py should request with the saved
    responses for issue 1, plus an issue 2 with no published texts yet. The
    real fetch code runs; only requests.get is replaced. Asking for any other
    URL fails the test, so a wrong URL can't go unnoticed."""

    def __init__(self):
        issues = load_fixture("journal_issues.json")
        issue_2_entry = copy.deepcopy(issues["data"][0])
        issue_2_entry["id"] = "issue-2"
        issue_2_entry["attributes"] |= {
            "number": "2",
            "projectId": ISSUE_2_PROJECT_ID,
            "projectSlug": "humanities-methods-in-librarianship-no-2",
            "title": "Humanities Methods in Librarianship, no. 2",
        }
        issues["data"].append(issue_2_entry)
        project_2 = load_fixture("project_issue_1.json")
        project_2["data"]["id"] = ISSUE_2_PROJECT_ID
        project_2["data"]["attributes"] |= {
            "title": "Humanities Methods in Librarianship, no. 2",
            "slug": "humanities-methods-in-librarianship-no-2",
        }
        project_2["included"] = []
        include = "?include=texts,textCategories"
        self.responses = {
            f"{API}/journals?filter[slug]=hml": load_fixture("journals.json"),
            f"{API}/journals/{HML_JOURNAL_ID}/relationships/journal_issues"
            "?page[size]=100": issues,
            f"{API}/projects/{ISSUE_1_PROJECT_ID}{include}": load_fixture(
                "project_issue_1.json"
            ),
            f"{API}/projects/{ISSUE_2_PROJECT_ID}{include}": project_2,
        }
        self.down = False  # set to True to answer every request with an error
        self.timeouts = []

    def get(self, url, timeout=None):
        self.timeouts.append(timeout)
        if url not in self.responses:
            pytest.fail(f"shorten.py asked Manifold for an unexpected URL: {url}")
        if self.down:
            return manifold_response(url, 503, {"errors": [{"status": "503"}]})
        return manifold_response(url, 200, self.responses[url])


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def get(url, **kwargs):
        pytest.fail(f"test tried to reach the network: {url}")

    monkeypatch.setattr(requests, "get", get)


@pytest.fixture
def manifold(monkeypatch):
    fake = FakeManifold()
    monkeypatch.setattr(requests, "get", fake.get)
    return fake


# Reading a redirect page the way a browser or link preview does


class RedirectPage(HTMLParser):
    """Parses a redirect page. Text and attribute values come back with
    HTML escapes undone, as a browser would show them."""

    def __init__(self, page):
        super().__init__()
        self.lang = None
        self.canonical = None
        self.meta = {}  # keyed by property, name or http-equiv
        self.title = ""
        self.script = ""
        self.links = []  # (href, text) for each <a>
        self.stray_text = ""  # text in <head> outside <title> and <script>
        self._inside = None
        self._in_head = False
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.lang = attrs.get("lang")
        elif tag == "head":
            self._in_head = True
        elif tag == "meta":
            key = attrs.get("property") or attrs.get("name") or attrs.get("http-equiv")
            if key:
                self.meta[key] = attrs["content"]
        elif tag == "link" and attrs.get("rel") == "canonical":
            self.canonical = attrs["href"]
        elif tag in ("title", "script"):
            self._inside = tag
        elif tag == "a":
            self._inside = "a"
            self._href, self._link_text = attrs.get("href"), ""

    def handle_endtag(self, tag):
        if tag == "head":
            self._in_head = False
        if tag == "a" and self._inside == "a":
            self.links.append((self._href, self._link_text))
        if tag == self._inside:
            self._inside = None

    def handle_data(self, data):
        if self._inside == "title":
            self.title += data
        elif self._inside == "script":
            self.script += data
        elif self._inside == "a":
            self._link_text += data
        elif self._in_head:
            self.stray_text += data.strip()

    def script_target(self):
        """The URL the page's script sends the browser to."""
        argument = re.fullmatch(r"location\.replace\((.*)\);", self.script).group(1)
        return json.loads(argument)

    def refresh_target(self):
        """The URL the page's meta refresh sends the browser to."""
        delay, _, target = self.meta["refresh"].partition("; url=")
        assert delay == "0"
        return target


def goes_to(page_file):
    return RedirectPage(page_file.read_text(encoding="utf-8")).refresh_target()


# --- Reading the Manifold API responses ---


def test_find_journal_id_picks_hml_out_of_all_journals():
    journals = load_fixture("journals.json")
    assert shorten.find_journal_id(journals) == HML_JOURNAL_ID


def test_parse_issues_keeps_only_issue_numbers_1_and_up():
    issues = shorten.parse_issues(load_fixture("journal_issues.json"))
    assert [issue["number"] for issue in issues] == [1]


def test_parse_issues_gives_project_details_for_issue_1():
    issues = shorten.parse_issues(load_fixture("journal_issues.json"))
    assert issues[0] == issue_1()


def test_parse_issues_skips_issues_without_a_number():
    response = {
        "data": [
            {
                "id": "x",
                "type": "journalIssues",
                "attributes": {
                    "number": "Special",
                    "projectId": "p",
                    "projectSlug": "s",
                    "title": "t",
                },
            }
        ]
    }
    assert shorten.parse_issues(response) == []


def test_parse_texts_lists_texts_in_table_of_contents_order():
    texts = shorten.parse_texts(load_fixture("project_issue_1.json"))
    assert [text["title"] for text in texts] == [
        "Metadata as Care: Cultivating Meaningful Access in Digital Archives",
        "Embracing Place and Naming Placelessness in Librarianship",
        "Reading Disrepair: Library Space and Institutional Value",
        "Ode to The Abode of All Known",
        "Pretend It’s Magic: The Story of a Library Management System",
        "Review of Triptych: Death, AI, and Librarianship",
        "Review of Hayek’s Bastards: The Neoliberal Roots of the Populist Right",
        "Review of How to Study Public Life",
    ]


def test_parse_texts_gives_id_category_subtitle_and_manifold_url():
    texts = shorten.parse_texts(load_fixture("project_issue_1.json"))
    assert texts[0] == {
        "id": METADATA_ID,
        "title": METADATA_TITLE,
        "subtitle": "Lisa M. Longenecker",
        "category": "Peer Reviewed",
        "target": METADATA_TARGET,
    }


def test_parse_texts_skips_unpublished_texts():
    project = {
        "included": [
            {
                "id": "c1",
                "type": "categories",
                "attributes": {"title": "Peer Reviewed", "position": 1},
            },
            {
                "id": "t1",
                "type": "texts",
                "attributes": {
                    "title": "Draft",
                    "subtitlePlaintext": "",
                    "slug": "draft",
                    "published": False,
                    "position": 1,
                },
                "relationships": {"category": {"data": {"id": "c1"}}},
            },
            {
                "id": "t2",
                "type": "texts",
                "attributes": {
                    "title": "Final",
                    "subtitlePlaintext": "",
                    "slug": "final",
                    "published": True,
                    "position": 2,
                },
                "relationships": {"category": {"data": {"id": "c1"}}},
            },
        ]
    }
    assert [text["title"] for text in shorten.parse_texts(project)] == ["Final"]


def test_parse_texts_keeps_a_text_with_no_category():
    texts = shorten.parse_texts(load_fixture("project_issue_2.json"))
    assert [(text["title"], text["category"], text["target"]) for text in texts] == [
        (
            "Call for Papers: Issue 2",
            "",
            "https://cuny.manifoldapp.org/read/"
            "call-for-papers-issue-2-e2d394c1-a129-4c08-8f99-2c8737e4b75a",
        )
    ]


def published_text(text_id, position, category_id):
    """A published text record from the project API, in the category with
    this id, or in none when category_id is None."""
    category = {"id": category_id} if category_id else None
    return {
        "id": text_id,
        "type": "texts",
        "attributes": {
            "title": text_id,
            "subtitlePlaintext": "",
            "slug": text_id.lower(),
            "published": True,
            "position": position,
        },
        "relationships": {"category": {"data": category}},
    }


def test_parse_texts_lists_uncategorized_texts_after_every_category():
    # Manifold's table of contents shows the uncategorized texts last,
    # ordered by position like the texts in each category.
    project = {
        "included": [
            {
                "id": "c1",
                "type": "categories",
                "attributes": {"title": "Peer Reviewed", "position": 3},
            },
            published_text("Guidelines", 2, None),
            published_text("Article", 5, "c1"),
            published_text("Call", 1, None),
        ]
    }
    assert [text["title"] for text in shorten.parse_texts(project)] == [
        "Article",
        "Call",
        "Guidelines",
    ]


def test_current_targets_maps_the_issue_project_to_its_manifold_page():
    current = shorten.current_targets(load_fixture("project_issue_1.json"))
    assert current[ISSUE_1_PROJECT_ID] == {
        "title": "Humanities Methods in Librarianship, no. 1",
        "subtitle": "",
        "target": ISSUE_1_TARGET,
    }


def test_current_targets_maps_each_text_to_its_reading_url_and_category():
    current = shorten.current_targets(load_fixture("project_issue_1.json"))
    assert current[METADATA_ID] == {
        "title": METADATA_TITLE,
        "subtitle": "Lisa M. Longenecker",
        "category": "Peer Reviewed",
        "target": METADATA_TARGET,
    }


def test_current_targets_gives_a_text_in_no_category_an_empty_one():
    # So taking a text out of its category on Manifold empties links.csv's
    # category column too, instead of leaving the old one there.
    current = shorten.current_targets(load_fixture("project_issue_2.json"))
    assert current["39cc1823-d1e5-4fc0-bd4a-bae44cd20f4f"]["category"] == ""


def test_current_targets_covers_the_issue_and_all_8_texts():
    current = shorten.current_targets(load_fixture("project_issue_1.json"))
    assert len(current) == 9


# --- Asking Manifold ---


def test_fetch_issues_finds_hmls_issues_on_manifold(manifold):
    assert shorten.fetch_issues() == [issue_1(), issue_2()]


def test_fetch_project_asks_for_texts_and_their_categories(manifold):
    project = shorten.fetch_project(ISSUE_1_PROJECT_ID)
    assert project == load_fixture("project_issue_1.json")


def test_requests_to_manifold_have_a_time_limit(manifold):
    shorten.fetch_issues()
    assert manifold.timeouts
    assert None not in manifold.timeouts


def test_a_manifold_error_stops_the_run(manifold):
    # Otherwise the workflow would read an error as "no new texts".
    manifold.down = True
    with pytest.raises(requests.HTTPError):
        shorten.fetch_issues()


# --- Proposing a short code from a title ---


def test_code_uses_the_main_title_before_the_colon():
    title = "Reading Disrepair: Library Space and Institutional Value"
    assert shorten.propose_code(title) == "reading-disrepair"


def test_code_stops_after_two_content_words():
    title = "Embracing Place and Naming Placelessness in Librarianship"
    assert shorten.propose_code(title) == "embracing-place"


def test_code_keeps_small_words_between_the_two_content_words():
    title = "Metadata as Care: Cultivating Meaningful Access in Digital Archives"
    assert shorten.propose_code(title) == "metadata-as-care"


def test_code_is_lowercase():
    assert shorten.propose_code("Ode to The Abode of All Known") == "ode-to-the-abode"


def test_code_drops_curly_and_straight_apostrophes():
    assert shorten.propose_code("Pretend It’s Magic: The Story") == "pretend-its-magic"
    assert shorten.propose_code("Pretend It's Magic: The Story") == "pretend-its-magic"


def test_code_turns_accented_letters_into_plain_letters():
    assert shorten.propose_code("Émigré Archives: A Study") == "emigre-archives"


def test_code_for_a_review_starts_with_review():
    title = "Review of Triptych: Death, AI, and Librarianship"
    assert shorten.propose_code(title) == "review-triptych"


def test_code_for_a_review_uses_the_reviewed_title():
    title = "Review of Hayek’s Bastards: The Neoliberal Roots of the Populist Right"
    assert shorten.propose_code(title) == "review-hayeks-bastards"


def test_code_for_a_review_without_a_colon():
    title = "Review of How to Study Public Life"
    assert shorten.propose_code(title) == "review-how-to-study"


def test_code_keeps_a_hyphenated_word_together():
    title = "Our Dis-ease: Avoiding Sexual Health Literacy"
    assert shorten.propose_code(title) == "our-dis-ease"


def test_code_counts_a_hyphenated_word_as_one_content_word():
    title = "Self-Care for Librarians"
    assert shorten.propose_code(title) == "self-care-for-librarians"


def test_code_for_a_title_without_latin_letters_is_text():
    assert shorten.propose_code("日本の図書館") == "text"


def test_code_for_a_review_of_a_title_without_latin_letters():
    assert shorten.propose_code("Review of Библиотека") == "review-text"


# --- `add`: new rows for an issue ---


def test_new_rows_for_issue_1_match_the_planned_short_links():
    rows = shorten.new_rows(issue_1(), issue_1_texts(), [])
    assert [row["path"] for row in rows] == [
        "1",
        "1/metadata-as-care",
        "1/embracing-place",
        "1/reading-disrepair",
        "1/ode-to-the-abode",
        "1/pretend-its-magic",
        "1/review-triptych",
        "1/review-hayeks-bastards",
        "1/review-how-to-study",
    ]


def test_new_rows_start_with_a_row_for_the_issue_itself():
    assert shorten.new_rows(issue_1(), [], []) == [issue_row()]


def test_new_rows_describe_each_text():
    rows = shorten.new_rows(issue_1(), issue_1_texts(), [])
    assert rows[1] == metadata_row()


def test_new_rows_add_nothing_when_run_twice():
    first_run = shorten.new_rows(issue_1(), issue_1_texts(), [])
    assert shorten.new_rows(issue_1(), issue_1_texts(), first_run) == []


def test_new_rows_skip_a_text_whose_code_an_editor_changed():
    existing = [issue_row(), metadata_row(path="1/care")]
    rows = shorten.new_rows(issue_1(), issue_1_texts()[:1], existing)
    assert rows == []


def test_new_rows_number_a_repeated_code():
    texts = [
        {
            "id": f"review-{n}",
            "title": title,
            "subtitle": "",
            "category": "Book Reviews",
            "target": f"https://example.org/{n}",
        }
        for n, title in enumerate(
            [
                "Review of Triptych",
                "Review of Triptych: A Second Look",
                "Review of Triptych: A Third Look",
            ]
        )
    ]
    rows = shorten.new_rows(issue_1(), texts, [])
    assert [row["path"] for row in rows] == [
        "1",
        "1/review-triptych",
        "1/review-triptych-2",
        "1/review-triptych-3",
    ]


def test_new_rows_avoid_a_code_already_in_links_csv():
    existing = [issue_row(), metadata_row()]
    texts = [
        {
            "id": "new",
            "title": "Metadata as Care, Again",
            "subtitle": "",
            "category": "Peer Reviewed",
            "target": "https://example.org/new",
        }
    ]
    rows = shorten.new_rows(issue_1(), texts, existing)
    assert [row["path"] for row in rows] == ["1/metadata-as-care-2"]


# --- `add`: which issue numbers are allowed ---


def test_issue_number_accepts_1():
    assert shorten.issue_number("1") == 1


@pytest.mark.parametrize("text", ["0", "-1", "one", ""])
def test_issue_number_refuses_anything_but_1_and_up(text):
    with pytest.raises(argparse.ArgumentTypeError):
        shorten.issue_number(text)


# --- `build`: refreshing targets from Manifold ---


def test_refresh_rows_follow_a_changed_manifold_slug():
    new_target = "https://cuny.manifoldapp.org/read/metadata-as-care-new-slug"
    current = {
        METADATA_ID: {
            "title": METADATA_TITLE,
            "subtitle": "Lisa M. Longenecker",
            "target": new_target,
        }
    }
    rows = shorten.refresh_rows([metadata_row()], current)
    assert rows == [metadata_row(target=new_target)]


def test_refresh_rows_update_the_title_but_never_the_path():
    current = {
        METADATA_ID: {
            "title": "Metadata as Care (Revised)",
            "subtitle": "Lisa M. Longenecker",
            "target": METADATA_TARGET,
        }
    }
    rows = shorten.refresh_rows([metadata_row()], current)
    assert rows == [metadata_row(title="Metadata as Care (Revised)")]


def test_refresh_rows_keep_the_last_target_when_a_text_is_missing():
    assert shorten.refresh_rows([metadata_row()], {}) == [metadata_row()]


def test_refresh_rows_update_the_issue_row_too():
    new_target = "https://cuny.manifoldapp.org/projects/hml-issue-1"
    current = {
        ISSUE_1_PROJECT_ID: {
            "title": "Humanities Methods in Librarianship, no. 1",
            "subtitle": "",
            "target": new_target,
        }
    }
    rows = shorten.refresh_rows([issue_row()], current)
    assert rows == [issue_row(target=new_target)]


# --- The redirect page ---


def test_render_page_sends_readers_to_the_target_three_ways():
    page = RedirectPage(shorten.render_page(metadata_row()))
    assert page.canonical == METADATA_TARGET
    assert page.refresh_target() == METADATA_TARGET
    assert page.script_target() == METADATA_TARGET


def test_render_page_is_in_english():
    assert RedirectPage(shorten.render_page(metadata_row())).lang == "en"


def test_render_page_names_the_text_in_the_browser_tab():
    assert RedirectPage(shorten.render_page(metadata_row())).title == METADATA_TITLE


def test_render_page_shows_a_link_for_readers_without_redirects():
    page = RedirectPage(shorten.render_page(metadata_row()))
    assert page.links == [(METADATA_TARGET, METADATA_TITLE)]


def test_render_page_has_link_preview_tags():
    meta = RedirectPage(shorten.render_page(metadata_row())).meta
    assert meta["og:title"] == METADATA_TITLE
    assert meta["og:description"] == "Lisa M. Longenecker"
    assert meta["og:url"] == METADATA_TARGET
    assert meta["og:site_name"] == "Humanities Methods in Librarianship"
    assert meta["twitter:card"] == "summary"


def test_render_page_has_a_preview_image_with_alt_text():
    meta = RedirectPage(shorten.render_page(metadata_row())).meta
    assert meta["og:image"] == "https://docs.humanitiesmethods.org/static/thumbnail.png"
    assert meta["og:image:alt"] == (
        "The HML logo: a drawing of a hand writing with a fountain pen"
    )


def test_render_page_leaves_out_an_empty_description():
    page = RedirectPage(shorten.render_page(issue_row()))
    assert "og:description" not in page.meta
    assert page.stray_text == ""


def test_render_page_shows_special_characters_in_the_title_as_text():
    title = 'Care & "Access" <Archives>'
    html = shorten.render_page(metadata_row(title=title))
    page = RedirectPage(html)
    assert page.title == title
    assert page.meta["og:title"] == title
    assert page.links == [(METADATA_TARGET, title)]
    assert "<Archives>" not in html


def test_render_page_has_no_jekyll_front_matter():
    assert not shorten.render_page(metadata_row()).startswith("---")


# --- Writing the pages into the docs site ---


def test_write_pages_writes_one_index_html_per_row(tmp_path):
    shorten.write_pages([issue_row(), metadata_row()], tmp_path)
    assert goes_to(tmp_path / "1" / "index.html") == ISSUE_1_TARGET
    assert goes_to(tmp_path / "1" / "metadata-as-care" / "index.html") == (
        METADATA_TARGET
    )


def test_write_pages_replaces_pages_from_an_earlier_build(tmp_path):
    shorten.write_pages([metadata_row(target=OLD_METADATA_TARGET)], tmp_path)
    shorten.write_pages([metadata_row()], tmp_path)
    assert goes_to(tmp_path / "1" / "metadata-as-care" / "index.html") == (
        METADATA_TARGET
    )


def test_write_pages_makes_the_issue_folder_for_a_text_page(tmp_path):
    # links.csv rows can come in any order, e.g. after an editor sorts them.
    shorten.write_pages([metadata_row()], tmp_path)
    assert (tmp_path / "1" / "metadata-as-care" / "index.html").exists()


def test_write_pages_leaves_the_rest_of_the_site_alone(tmp_path):
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "1014.1.jpg").write_bytes(b"image")
    shorten.write_pages([issue_row(), metadata_row()], tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["1", "static"]
    assert (tmp_path / "static" / "1014.1.jpg").read_bytes() == b"image"


# --- links.csv ---


def test_links_csv_round_trip(tmp_path):
    csv_path = tmp_path / "links.csv"
    shorten.write_links(csv_path, [issue_row(), metadata_row()])
    assert shorten.read_links(csv_path) == [issue_row(), metadata_row()]


def test_links_csv_columns_are_in_a_fixed_order(tmp_path):
    csv_path = tmp_path / "links.csv"
    shorten.write_links(csv_path, [issue_row()])
    header = csv_path.read_text(encoding="utf-8").splitlines()[0]
    assert header == "path,kind,manifold_id,category,title,subtitle,target"


def test_validate_links_accepts_good_rows():
    assert shorten.validate_links([issue_row(), metadata_row()]) == []


def test_validate_links_flags_a_repeated_path():
    rows = [metadata_row(), metadata_row(manifold_id="another-text")]
    problems = shorten.validate_links(rows)
    assert len(problems) == 1
    assert "1/metadata-as-care" in problems[0]


def test_validate_links_flags_capital_letters_in_a_code():
    problems = shorten.validate_links([metadata_row(path="1/Metadata-As-Care")])
    assert len(problems) == 1


def test_validate_links_flags_spaces_in_a_code():
    problems = shorten.validate_links([metadata_row(path="1/metadata as care")])
    assert len(problems) == 1


def test_validate_links_flags_a_text_row_without_a_code():
    problems = shorten.validate_links([metadata_row(path="1")])
    assert len(problems) == 1


def test_validate_links_flags_a_path_outside_an_issue_folder():
    problems = shorten.validate_links([metadata_row(path="static/metadata-as-care")])
    assert len(problems) == 1


def test_validate_links_flags_issue_0():
    problems = shorten.validate_links([metadata_row(path="0/metadata-as-care")])
    assert len(problems) == 1


def test_validate_links_flags_a_path_that_climbs_out_of_the_site():
    problems = shorten.validate_links([metadata_row(path="1/../../etc")])
    assert len(problems) == 1


def test_validate_links_flags_an_unknown_kind():
    problems = shorten.validate_links([metadata_row(kind="article")])
    assert len(problems) == 1


def test_validate_links_flags_an_unquoted_comma(tmp_path):
    csv_path = tmp_path / "links.csv"
    csv_path.write_text(
        "path,kind,manifold_id,category,title,subtitle,target\n"
        "1/care,text,id-1,Peer Reviewed,Care, Again,Author,https://example.org/a\n",
        encoding="utf-8",
    )
    problems = shorten.validate_links(shorten.read_links(csv_path))
    assert len(problems) == 1
    assert "columns" in problems[0]


def test_validate_links_flags_a_missing_value(tmp_path):
    csv_path = tmp_path / "links.csv"
    csv_path.write_text(
        "path,kind,manifold_id,category,title,subtitle,target\n"
        "1/care,text,id-1,Peer Reviewed,Care,Author\n",
        encoding="utf-8",
    )
    problems = shorten.validate_links(shorten.read_links(csv_path))
    assert len(problems) == 1
    assert "columns" in problems[0]


def test_committed_links_csv_is_valid():
    # Guards hand edits: CI runs this before building any pages.
    assert shorten.validate_links(shorten.read_links(shorten.LINKS_CSV)) == []


# --- `add`: finding the requested issue ---


def test_find_issue_returns_the_requested_issue():
    issues = shorten.parse_issues(load_fixture("journal_issues.json"))
    assert shorten.find_issue(issues, 1) == issue_1()


def test_find_issue_explains_an_issue_not_on_manifold_yet():
    issues = shorten.parse_issues(load_fixture("journal_issues.json"))
    with pytest.raises(SystemExit, match="Issue 2 isn't on Manifold yet"):
        shorten.find_issue(issues, 2)


# --- `add`: checking Manifold for new texts ---


def test_add_without_an_issue_number_checks_every_issue(tmp_path, manifold):
    csv_path = tmp_path / "links.csv"
    shorten.write_links(csv_path, [issue_row(), metadata_row()])
    shorten.add(csv_path=csv_path)
    assert [row["path"] for row in shorten.read_links(csv_path)] == [
        "1",
        "1/metadata-as-care",
        "1/embracing-place",
        "1/reading-disrepair",
        "1/ode-to-the-abode",
        "1/pretend-its-magic",
        "1/review-triptych",
        "1/review-hayeks-bastards",
        "1/review-how-to-study",
        "2",
    ]


def test_add_with_an_issue_number_checks_only_that_issue(tmp_path, manifold):
    csv_path = tmp_path / "links.csv"
    shorten.add(2, csv_path)
    assert [row["path"] for row in shorten.read_links(csv_path)] == ["2"]


def test_add_prints_the_new_short_links(tmp_path, manifold, capsys):
    shorten.add(2, tmp_path / "links.csv")
    assert (
        "https://docs.humanitiesmethods.org/2  "
        "Humanities Methods in Librarianship, no. 2"
    ) in capsys.readouterr().out


def test_add_leaves_links_csv_unchanged_when_nothing_is_new(tmp_path, manifold):
    # The workflow opens a pull request only when links.csv changes.
    csv_path = tmp_path / "links.csv"
    rows = shorten.new_rows(issue_1(), issue_1_texts(), [])
    shorten.write_links(csv_path, rows + shorten.new_rows(issue_2(), [], rows))
    before = csv_path.read_bytes()
    shorten.add(csv_path=csv_path)
    assert csv_path.read_bytes() == before


# --- `build`: refreshing links.csv and writing the pages ---


def test_build_refreshes_links_csv_from_manifold(tmp_path, manifold):
    csv_path = tmp_path / "links.csv"
    stale = [issue_row(title="Old Title"), metadata_row(target=OLD_METADATA_TARGET)]
    shorten.write_links(csv_path, stale)
    shorten.build(csv_path, tmp_path / "site")
    assert shorten.read_links(csv_path) == [issue_row(), metadata_row()]


def test_build_copies_a_category_set_on_manifold_to_links_csv(tmp_path, manifold):
    # The COinS spans skip texts with no category, so fixing a text's
    # category on Manifold has to reach links.csv.
    csv_path = tmp_path / "links.csv"
    shorten.write_links(csv_path, [issue_row(), metadata_row(category="")])
    shorten.build(csv_path, tmp_path / "site")
    assert shorten.read_links(csv_path) == [issue_row(), metadata_row()]


def test_build_writes_pages_that_go_to_manifolds_current_urls(tmp_path, manifold):
    csv_path = tmp_path / "links.csv"
    shorten.write_links(
        csv_path, [issue_row(), metadata_row(target=OLD_METADATA_TARGET)]
    )
    site = tmp_path / "site"
    shorten.build(csv_path, site)
    assert goes_to(site / "1" / "index.html") == ISSUE_1_TARGET
    assert goes_to(site / "1" / "metadata-as-care" / "index.html") == METADATA_TARGET


def test_build_keeps_a_link_whose_text_is_gone_from_manifold(tmp_path, manifold):
    withdrawn = metadata_row(
        path="1/withdrawn",
        manifold_id="withdrawn-text",
        target="https://cuny.manifoldapp.org/read/withdrawn",
    )
    csv_path = tmp_path / "links.csv"
    shorten.write_links(csv_path, [issue_row(), withdrawn])
    site = tmp_path / "site"
    shorten.build(csv_path, site)
    assert shorten.read_links(csv_path) == [issue_row(), withdrawn]
    assert goes_to(site / "1" / "withdrawn" / "index.html") == withdrawn["target"]


def test_build_changes_nothing_when_manifold_is_down(tmp_path, manifold):
    manifold.down = True
    csv_path = tmp_path / "links.csv"
    shorten.write_links(
        csv_path, [issue_row(), metadata_row(target=OLD_METADATA_TARGET)]
    )
    before = csv_path.read_bytes()
    with pytest.raises(requests.HTTPError):
        shorten.build(csv_path, tmp_path / "site")
    assert csv_path.read_bytes() == before
    assert not (tmp_path / "site").exists()


# --- `build`: refusing a broken links.csv ---


def test_check_links_lets_good_rows_through():
    shorten.check_links([issue_row(), metadata_row()])  # does not stop


def test_check_links_stops_and_names_the_bad_path():
    with pytest.raises(SystemExit, match="1/Metadata-As-Care"):
        shorten.check_links([metadata_row(path="1/Metadata-As-Care")])


def test_build_writes_nothing_from_a_broken_links_csv(tmp_path):
    csv_path = tmp_path / "links.csv"
    shorten.write_links(csv_path, [metadata_row(path="1/bad code")])
    with pytest.raises(SystemExit):
        shorten.build(csv_path, tmp_path / "site")
    assert not (tmp_path / "site").exists()


# --- The command line ---


@pytest.fixture
def commands(monkeypatch):
    """Record what main() asks add() and build() to do, instead of letting
    them run against the real links.csv, site and Manifold."""
    calls = []
    monkeypatch.setattr(
        shorten, "add", lambda number=None: calls.append(("add", number))
    )
    monkeypatch.setattr(shorten, "build", lambda: calls.append(("build",)))
    return calls


def run_command_line(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["shorten.py", *args])
    shorten.main()


@pytest.mark.parametrize(
    "args, call",
    [
        (["add", "3"], ("add", 3)),
        (["add"], ("add", None)),
        (["build"], ("build",)),
    ],
)
def test_command_line_runs_the_command_asked_for(monkeypatch, commands, args, call):
    run_command_line(monkeypatch, *args)
    assert commands == [call]


@pytest.mark.parametrize("args", [[], ["add", "0"], ["add", "one"], ["publish"]])
def test_command_line_refuses_missing_or_bad_arguments(monkeypatch, commands, args):
    with pytest.raises(SystemExit) as stopped:
        run_command_line(monkeypatch, *args)
    assert stopped.value.code == 2
    assert commands == []
