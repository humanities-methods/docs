"""Tests for the COinS span generator.

Most tests call coins.py's functions on small CSV files written to a
temporary folder. The tests at the end run coins.py as a script, the way an
editor or the GitHub Actions workflow does, in a copy of the repo layout.
Two tests read the committed CSV files, to catch a hand edit that breaks them.
"""

import argparse
import csv
import html
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote

import pytest

import coins

ROW = {
    "path": "1/care-and-compliance",
    "kind": "text",
    "manifold_id": "f2fc31dd-9f74-4e13-af18-0e94b12d6bc3",
    "category": "Peer Reviewed",
    "title": "Care and Compliance: Problematising Access in Open Publishing,"
    " Libraries, and Disability Culture",
    "subtitle": "Scout Bell",
    "target": "https://cuny.manifoldapp.org/read/care-and-compliance-problematising"
    "-access-in-open-publishing-libraries-and-disability-culture"
    "-d3f5fb34-afad-4f5d-b183-054021aef621",
}


def pairs(span):
    """Decode a span's title attribute back into (key, value) pairs."""
    title = html.unescape(re.search(r'title="([^"]*)"', span).group(1))
    return [tuple(unquote(p) for p in pair.split("=", 1)) for pair in title.split("&")]


# Bylines


def test_byline_with_one_author():
    assert coins.byline_authors("Lisa M. Longenecker") == ["Longenecker, Lisa M."]


def test_byline_keeps_a_hyphenated_surname():
    assert coins.byline_authors("J. Morgan Rowe-Morris") == ["Rowe-Morris, J. Morgan"]


def test_byline_with_two_authors():
    assert coins.byline_authors("Ana Ruiz and Ben Okafor") == [
        "Ruiz, Ana",
        "Okafor, Ben",
    ]


def test_byline_with_three_authors_and_a_serial_comma():
    assert coins.byline_authors("Ana Ruiz, Ben Okafor, and Cy Tran") == [
        "Ruiz, Ana",
        "Okafor, Ben",
        "Tran, Cy",
    ]


def test_byline_with_an_ampersand():
    assert coins.byline_authors("Ana Ruiz & Ben Okafor") == ["Ruiz, Ana", "Okafor, Ben"]


def test_byline_with_a_single_name():
    assert coins.byline_authors("Prince") == ["Prince"]


def test_byline_ignores_spaces_around_it():
    assert coins.byline_authors("  Ana Ruiz and Ben Okafor ") == [
        "Ruiz, Ana",
        "Okafor, Ben",
    ]


def test_empty_byline_has_no_authors():
    assert coins.byline_authors("") == []


# Authors from coins_authors.csv


def test_author_overrides_ignore_a_trailing_semicolon(tmp_path):
    path = tmp_path / "coins_authors.csv"
    path.write_text('path,authors\n1/editorial,"Eaton, Mark; "\n', encoding="utf-8")
    assert coins.read_author_overrides(path) == {"1/editorial": ["Eaton, Mark"]}


# Spans


def test_span_has_the_class_zotero_looks_for():
    span = coins.coins_span(ROW, 1, "2026-10-23", ["Bell, Scout"])
    assert span.startswith('<span class="Z3988" title="')
    assert span.endswith("></span>")


def test_span_describes_a_journal_article():
    found = dict(pairs(coins.coins_span(ROW, 1, "2026-10-23", ["Bell, Scout"])))
    assert found["ctx_ver"] == "Z39.88-2004"
    assert found["rft_val_fmt"] == "info:ofi/fmt:kev:mtx:journal"
    assert found["rft.genre"] == "article"


def test_span_round_trips_the_citation():
    found = dict(pairs(coins.coins_span(ROW, 1, "2026-10-23", ["Bell, Scout"])))
    assert found["rft.atitle"] == ROW["title"]
    assert found["rft.jtitle"] == "Humanities Methods in Librarianship"
    assert found["rft.issue"] == "1"
    assert found["rft.date"] == "2026-10-23"
    assert found["rft.au"] == "Bell, Scout"
    assert found["rft_id"] == ROW["target"]
    assert found["rft.language"] == "en"


def test_span_has_one_au_per_author_in_byline_order():
    span = coins.coins_span(ROW, 1, None, ["Ruiz, Ana", "Okafor, Ben"])
    assert [v for k, v in pairs(span) if k == "rft.au"] == ["Ruiz, Ana", "Okafor, Ben"]


def test_span_never_uses_aulast_or_aufirst():
    span = coins.coins_span(ROW, 1, None, ["Bell, Scout"])
    assert not any(k in ("rft.aulast", "rft.aufirst") for k, _ in pairs(span))


def test_span_leaves_out_a_missing_date_and_issn():
    keys = [k for k, _ in pairs(coins.coins_span(ROW, 1, None, ["Bell, Scout"]))]
    assert "rft.date" not in keys
    assert "rft.issn" not in keys


def test_span_includes_an_issn_once_set():
    span = coins.coins_span(ROW, 1, None, ["Bell, Scout"], issn="1234-5678")
    assert dict(pairs(span))["rft.issn"] == "1234-5678"


def test_span_escapes_ampersands_between_pairs():
    span = coins.coins_span(ROW, 1, None, ["Bell, Scout"])
    title = re.search(r'title="([^"]*)"', span).group(1)
    assert "&amp;rft.atitle=" in title
    assert "&rft" not in title.replace("&amp;rft", "")


def test_span_percent_encodes_spaces_commas_and_colons():
    title = coins.context_object(ROW, 1, None, ["Bell, Scout"])
    assert "rft.au=Bell%2C%20Scout" in title
    assert "Care%20and%20Compliance%3A%20" in title
    assert " " not in title


def test_span_percent_encodes_curly_apostrophes_as_utf8():
    row = ROW | {"title": "Pretend It’s Magic"}
    assert "It%E2%80%99s" in coins.context_object(row, 1, None, [])


def test_span_never_contains_a_bare_quote():
    row = ROW | {"title": 'A "quoted" title'}
    span = coins.coins_span(row, 1, None, [])
    assert span.count('"') == 4  # only the two attributes' own quotes


def test_span_can_hold_a_zero_width_space():
    span = coins.coins_span(ROW, 1, None, [], filler="&#8203;")
    assert span.endswith(">&#8203;</span>")


# Generating an issue

HEADER = "path,kind,manifold_id,category,title,subtitle,target\n"


def write_links(tmp_path, rows_csv):
    path = tmp_path / "links.csv"
    path.write_text(HEADER + rows_csv, encoding="utf-8")
    return path


LINKS = (
    '1,issue,p1,,"Humanities Methods in Librarianship, no. 1",,https://x/p\n'
    "1/one,text,t1,Peer Reviewed,First Title,Ana Ruiz,https://x/read/one\n"
    "1/editorial,text,t2,Editorial,Editorial,,https://x/read/ed\n"
    "2/next,text,t3,Peer Reviewed,Next Issue,Cy Tran,https://x/read/next\n"
)

# The exact text an editor pastes for issue 1 of LINKS, dated 2026. Written
# out by hand, not generated: each value is percent-encoded (space %20,
# comma %2C, colon %3A, slash %2F), the pairs are joined with &, and the
# result is HTML-escaped for the title attribute, so & becomes &amp;.
ISSUE_1_SPANS = (
    "<!-- 1/one: First Title -->\n"
    '<span class="Z3988" title="ctx_ver=Z39.88-2004'
    "&amp;rft_val_fmt=info%3Aofi%2Ffmt%3Akev%3Amtx%3Ajournal"
    "&amp;rft.genre=article"
    "&amp;rft.atitle=First%20Title"
    "&amp;rft.jtitle=Humanities%20Methods%20in%20Librarianship"
    "&amp;rft.issue=1"
    "&amp;rft.date=2026"
    "&amp;rft.au=Ruiz%2C%20Ana"
    "&amp;rft_id=https%3A%2F%2Fx%2Fread%2Fone"
    "&amp;rft.language=en"
    '"></span>\n'
    "\n"
    "<!-- 1/editorial: Editorial -->\n"
    '<span class="Z3988" title="ctx_ver=Z39.88-2004'
    "&amp;rft_val_fmt=info%3Aofi%2Ffmt%3Akev%3Amtx%3Ajournal"
    "&amp;rft.genre=article"
    "&amp;rft.atitle=Editorial"
    "&amp;rft.jtitle=Humanities%20Methods%20in%20Librarianship"
    "&amp;rft.issue=1"
    "&amp;rft.date=2026"
    "&amp;rft_id=https%3A%2F%2Fx%2Fread%2Fed"
    "&amp;rft.language=en"
    '"></span>\n'
)


def test_generate_gives_the_exact_spans_to_paste(tmp_path):
    output, _ = coins.generate(
        1, "2026", write_links(tmp_path, LINKS), tmp_path / "none.csv"
    )
    assert output == ISSUE_1_SPANS


def test_generate_leaves_out_texts_from_issue_10(tmp_path):
    links = LINKS + "10/later,text,t9,Essay,Later Title,Ana Ruiz,https://x/read/l\n"
    output, _ = coins.generate(
        1, None, write_links(tmp_path, links), tmp_path / "none.csv"
    )
    assert "10/later" not in output


def test_generate_warns_about_a_text_without_authors(tmp_path):
    _, warnings = coins.generate(
        1, None, write_links(tmp_path, LINKS), tmp_path / "none.csv"
    )
    assert len(warnings) == 1
    assert warnings[0].startswith("1/editorial:")


def test_generate_prefers_authors_from_coins_authors_csv(tmp_path):
    authors = tmp_path / "coins_authors.csv"
    authors.write_text(
        'path,authors\n1/editorial,"Eaton, Mark; de la Cruz, Ana"\n', encoding="utf-8"
    )
    output, warnings = coins.generate(1, None, write_links(tmp_path, LINKS), authors)
    assert warnings == []
    assert "rft.au=Eaton%2C%20Mark&amp;rft.au=de%20la%20Cruz%2C%20Ana" in output


def test_generate_warns_about_a_plus_sign_zotero_would_drop(tmp_path):
    links = (
        LINKS + "1/plus,text,t5,Essay,C++ in the Library,Ana Ruiz,https://x/read/p\n"
    )
    _, warnings = coins.generate(1, None, write_links(tmp_path, links), tmp_path / "x")
    assert any(w.startswith("1/plus:") for w in warnings)


def test_generate_stops_for_an_issue_with_no_texts(tmp_path):
    with pytest.raises(SystemExit, match="issue 3"):
        coins.generate(3, None, write_links(tmp_path, LINKS), tmp_path / "none.csv")


def test_generate_skips_a_text_with_no_category_and_says_so(tmp_path):
    # A text in no Manifold category, such as a call for papers, isn't an
    # article, but an article left out of a category by mistake looks the same.
    links = LINKS + "1/call,text,t6,,Call for Papers,Ed Board,https://x/read/call\n"
    output, warnings = coins.generate(
        1, "2026", write_links(tmp_path, links), tmp_path / "none.csv"
    )
    assert output == ISSUE_1_SPANS
    [note] = [w for w in warnings if w.startswith("1/call:")]
    assert "in a category on Manifold" in note


def test_generate_stops_for_an_issue_whose_texts_all_lack_a_category(tmp_path):
    links = LINKS + "3/call,text,t6,,Call for Papers,Ed Board,https://x/read/call\n"
    with pytest.raises(SystemExit, match="issue 3") as stop:
        coins.generate(3, None, write_links(tmp_path, links), tmp_path / "none.csv")
    assert "3/call" in str(stop.value)
    assert "in a category on Manifold" in str(stop.value)


def test_comment_turns_a_double_hyphen_into_a_dash(tmp_path):
    # "--" can't appear inside an HTML comment.
    links = LINKS + "1/dash,text,t4,Essay,Before--After,Ana Ruiz,https://x/read/d\n"
    output, _ = coins.generate(1, None, write_links(tmp_path, links), tmp_path / "x")
    assert "<!-- 1/dash: Before–After -->" in output
    for comment in re.findall(r"<!--(.*?)-->", output, re.S):
        assert "--" not in comment


def test_read_links_stops_when_links_csv_is_missing(tmp_path):
    with pytest.raises(SystemExit, match="next to _shortener"):
        coins.read_links(tmp_path / "links.csv")


def test_read_links_stops_when_a_needed_column_is_missing(tmp_path):
    path = tmp_path / "links.csv"
    path.write_text("path,kind,title,target\n1/a,text,A,https://x\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="subtitle"):
        coins.read_links(path)


def test_read_links_needs_the_category_column(tmp_path):
    path = tmp_path / "links.csv"
    path.write_text(
        "path,kind,title,subtitle,target\n1/a,text,A,,https://x\n", encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="category"):
        coins.read_links(path)


def test_read_links_stops_on_an_unquoted_comma(tmp_path):
    path = write_links(
        tmp_path, "1/a,text,t1,Essay,Title, With Comma,Ana Ruiz,https://x\n"
    )
    with pytest.raises(SystemExit, match="1/a"):
        coins.read_links(path)


def test_issue_number_accepts_1():
    assert coins.issue_number("1") == 1


@pytest.mark.parametrize("text", ["0", "-1", "one", ""])
def test_issue_number_refuses_anything_but_1_and_up(text):
    with pytest.raises(argparse.ArgumentTypeError):
        coins.issue_number(text)


@pytest.mark.parametrize("text", ["2026", "2026-10-23"])
def test_publication_date_accepts_a_year_or_a_full_date(text):
    assert coins.publication_date(text) == text


@pytest.mark.parametrize("text", ["10/23/2026", "2026-1-5", "26", "Oct 2026"])
def test_publication_date_refuses_another_format(text):
    with pytest.raises(argparse.ArgumentTypeError):
        coins.publication_date(text)


# The committed CSV files


def test_every_text_with_a_category_in_the_committed_links_csv_gets_a_span():
    # Lists the texts with the csv module, not coins.read_links, and names no
    # counts, so adding a text can't break this test but losing one can.
    with open(coins.LINKS_CSV, newline="", encoding="utf-8") as f:
        texts = [
            row["path"]
            for row in csv.DictReader(f)
            if row["kind"] == "text" and row["category"]
        ]
    by_issue = {}
    for path in texts:
        by_issue.setdefault(int(path.split("/")[0]), []).append(path)
    for issue, paths in by_issue.items():
        output, _ = coins.generate(issue, "2026")
        assert re.findall(r"<!-- (\S+): ", output) == paths


def test_committed_issue_dates_cover_every_issue_in_links_csv():
    dates = coins.read_issue_dates(coins.ISSUE_DATES_CSV)
    for issue in coins.issues_in(coins.read_links(coins.LINKS_CSV)):
        assert str(issue) in dates, f"add issue {issue} to issue_dates.csv"


# Writing every issue (what the GitHub Actions workflow runs)


def write_dates(tmp_path, text):
    path = tmp_path / "issue_dates.csv"
    path.write_text("issue,date\n" + text, encoding="utf-8")
    return path


def test_issues_in_lists_each_issue_with_texts_once(tmp_path):
    rows = coins.read_links(write_links(tmp_path, LINKS))
    assert coins.issues_in(rows) == [1, 2]


def test_issues_in_leaves_out_an_issue_whose_texts_all_lack_a_category(tmp_path):
    links = LINKS + "3/call,text,t6,,Call for Papers,Ed Board,https://x/read/call\n"
    rows = coins.read_links(write_links(tmp_path, links))
    assert coins.issues_in(rows) == [1, 2]


def test_issue_dates_ignore_spaces_around_values(tmp_path):
    assert coins.read_issue_dates(write_dates(tmp_path, " 1 , 2026 \n")) == {
        "1": "2026"
    }


def test_issue_dates_refuse_a_badly_formatted_date(tmp_path):
    with pytest.raises(SystemExit, match="issue 1"):
        coins.read_issue_dates(write_dates(tmp_path, "1,Oct 2026\n"))


def test_write_all_writes_one_file_per_issue(tmp_path):
    spans = tmp_path / "spans"
    coins.write_all(
        write_links(tmp_path, LINKS),
        tmp_path / "none.csv",
        write_dates(tmp_path, "1,2026\n2,2027\n"),
        spans,
    )
    assert sorted(p.name for p in spans.iterdir()) == ["1.html", "2.html"]
    assert (spans / "1.html").read_text(encoding="utf-8") == ISSUE_1_SPANS
    assert "rft.date=2027&amp;" in (spans / "2.html").read_text(encoding="utf-8")


def test_write_all_warns_about_an_issue_without_a_date(tmp_path):
    spans = tmp_path / "spans"
    warnings = coins.write_all(
        write_links(tmp_path, LINKS),
        tmp_path / "none.csv",
        write_dates(tmp_path, "1,2026\n"),
        spans,
    )
    assert any(w.startswith("issue 2:") for w in warnings)
    assert "rft.date" not in (spans / "2.html").read_text(encoding="utf-8")


def test_write_all_works_without_an_issue_dates_file(tmp_path):
    spans = tmp_path / "spans"
    warnings = coins.write_all(
        write_links(tmp_path, LINKS),
        tmp_path / "none.csv",
        tmp_path / "no_dates.csv",
        spans,
    )
    assert any(w.startswith("issue 1:") for w in warnings)
    assert any(w.startswith("issue 2:") for w in warnings)
    assert "rft.date" not in (spans / "1.html").read_text(encoding="utf-8")


def test_write_all_passes_on_warnings_about_texts(tmp_path):
    warnings = coins.write_all(
        write_links(tmp_path, LINKS),
        tmp_path / "none.csv",
        write_dates(tmp_path, "1,2026\n2,2027\n"),
        tmp_path / "spans",
    )
    assert any(w.startswith("1/editorial:") for w in warnings)


def test_write_all_skips_an_issue_whose_texts_all_lack_a_category(tmp_path):
    # Issue 3 has only a call for papers, so it needs no date yet.
    links = LINKS + "3/call,text,t6,,Call for Papers,Ed Board,https://x/read/call\n"
    spans = tmp_path / "spans"
    warnings = coins.write_all(
        write_links(tmp_path, links),
        tmp_path / "none.csv",
        write_dates(tmp_path, "1,2026\n2,2027\n"),
        spans,
    )
    assert sorted(p.name for p in spans.iterdir()) == ["1.html", "2.html"]
    assert [w for w in warnings if w.startswith("3/call:")] != []
    assert not any(w.startswith("issue 3:") for w in warnings)


def test_write_all_notes_each_text_with_no_category_once(tmp_path):
    links = (
        LINKS
        + "1/call,text,t6,,Call for Papers,Ed Board,https://x/read/call\n"
        + "3/call,text,t7,,Call for Papers,Ed Board,https://x/read/call-3\n"
    )
    warnings = coins.write_all(
        write_links(tmp_path, links),
        tmp_path / "none.csv",
        write_dates(tmp_path, "1,2026\n2,2027\n"),
        tmp_path / "spans",
    )
    assert len([w for w in warnings if w.startswith("1/call:")]) == 1
    assert len([w for w in warnings if w.startswith("3/call:")]) == 1


def test_write_all_passes_the_zero_width_space_through(tmp_path):
    spans = tmp_path / "spans"
    coins.write_all(
        write_links(tmp_path, LINKS),
        tmp_path / "none.csv",
        write_dates(tmp_path, "1,2026\n"),
        spans,
        filler="&#8203;",
    )
    assert ">&#8203;</span>" in (spans / "1.html").read_text(encoding="utf-8")


def test_write_all_is_stable_when_run_twice(tmp_path):
    spans = tmp_path / "spans"
    args = (
        write_links(tmp_path, LINKS),
        tmp_path / "none.csv",
        write_dates(tmp_path, "1,2026\n2,2027\n"),
        spans,
    )
    coins.write_all(*args)
    first = (spans / "1.html").read_text(encoding="utf-8")
    coins.write_all(*args)
    assert (spans / "1.html").read_text(encoding="utf-8") == first


# Running coins.py as a script


def run_coins(tmp_path, *args, dates="1,2026\n2,2027\n"):
    """Run coins.py the way an editor or the workflow does, in a copy of the
    repo layout: _coins/src/coins.py next to _shortener/links.csv (holding
    LINKS) and _coins/issue_dates.csv. Nothing in the real repo is touched."""
    src = tmp_path / "_coins" / "src"
    src.mkdir(parents=True)
    shutil.copy(coins.__file__, src / "coins.py")
    write_dates(tmp_path / "_coins", dates)
    (tmp_path / "_shortener").mkdir()
    write_links(tmp_path / "_shortener", LINKS)
    return subprocess.run(
        [sys.executable, str(src / "coins.py"), *args],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )


def test_script_prints_the_spans_for_one_issue(tmp_path):
    result = run_coins(tmp_path, "1", "--date", "2026")
    assert result.returncode == 0
    assert result.stdout == ISSUE_1_SPANS


def test_script_prints_notes_separately_from_the_spans(tmp_path):
    result = run_coins(tmp_path, "1", "--date", "2026")
    assert "Note: 1/editorial:" in result.stderr
    assert "Note:" not in result.stdout


def test_script_can_also_save_the_spans_to_a_file(tmp_path):
    out = tmp_path / "spans-for-issue-1.html"
    result = run_coins(tmp_path, "1", "--date", "2026", "--out", str(out))
    assert out.read_text(encoding="utf-8") == ISSUE_1_SPANS
    assert result.stdout == ISSUE_1_SPANS


def test_script_puts_a_zero_width_space_in_spans_on_request(tmp_path):
    result = run_coins(tmp_path, "1", "--zwsp")
    assert result.stdout.count(">&#8203;</span>") == 2


def test_script_writes_every_issue_with_dates_from_issue_dates_csv(tmp_path):
    result = run_coins(tmp_path, "--write")
    spans = tmp_path / "_coins" / "spans"
    assert result.returncode == 0
    assert sorted(p.name for p in spans.iterdir()) == ["1.html", "2.html"]
    assert (spans / "1.html").read_text(encoding="utf-8") == ISSUE_1_SPANS


@pytest.mark.parametrize(
    "args",
    [["--write", "1"], ["--write", "--date", "2026"], ["--write", "--out", "x.html"]],
)
def test_script_refuses_write_with_an_issue_date_or_out(tmp_path, args):
    result = run_coins(tmp_path, *args)
    assert result.returncode == 2
    assert "--write covers every issue" in result.stderr
    assert not (tmp_path / "_coins" / "spans").exists()


@pytest.mark.parametrize("args", [[], ["0"], ["1", "--date", "10/23/2026"]])
def test_script_refuses_missing_or_bad_arguments(tmp_path, args):
    result = run_coins(tmp_path, *args)
    assert result.returncode == 2
    assert result.stdout == ""
