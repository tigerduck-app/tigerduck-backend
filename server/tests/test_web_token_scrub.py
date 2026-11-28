"""The B8 scrub (docs/web-sessions.md, section 8): no Moodle token in what a
web session reads, in any case and any encoding."""

from __future__ import annotations

import pytest

from server.sync.token_scrub import scrub_assignment, scrub_html, scrub_url

SECRET = "0123456789abcdef0123456789abcdef"
FILE = "https://moodle.ntust.edu.tw/webservice/pluginfile.php/9/mod_assign/intro/a.png"


@pytest.mark.parametrize(
    "html",
    [
        f'<img src="{FILE}?token={SECRET}">',
        f'<img src="{FILE}?TOKEN={SECRET}">',
        f'<img src="{FILE}?forcedownload=1&amp;token={SECRET}">',
        f'<img src="{FILE}?forcedownload=1&token={SECRET}&x=2">',
        f'<a href="{FILE}?wstoken={SECRET}">a</a>',
        f'<a href="{FILE}?WsToken={SECRET}#top">a</a>',
        f'<a href="{FILE}?privatetoken={SECRET}">a</a>',
        f'<a href="{FILE}?id=1%26wstoken%3D{SECRET}">a</a>',
        f'<a href="{FILE}?id=1%2526wstoken%253D{SECRET}">a</a>',
        f'<a href="{FILE}?id=1&#38;w&#115;token&#61;{SECRET}">a</a>',
        f'<a href="{FILE}?id=1&#x26;%77s%74oken=0{SECRET[1:]}">a</a>',
        f"<a href='{FILE}?token={SECRET}'>single quotes</a>",
        f"<a href={FILE}?token={SECRET}>unquoted</a>",
        f'<p>Open {FILE}?token={SECRET} in the app.</p>',
        f'<div style="background:url({FILE}?token={SECRET})"></div>',
        f'<img srcset="{FILE}?token={SECRET} 1x, {FILE}?token={SECRET} 2x">',
        f'<a href="{FILE}#token={SECRET}">fragment</a>',
        f'<a href="https://moodle.ntust.edu.tw/tokenpluginfile.php/{SECRET}/9/a.pdf">a</a>',
        f'<a href="https://moodle.ntust.edu.tw/TokenPluginFile.php/{SECRET}/9/a.pdf">a</a>',
        # A URL parser drops tabs and line breaks, so each of these is a wstoken.
        f'<a href="{FILE}?id=4&amp;ws&#9;token={SECRET}">tab reference</a>',
        f'<a href="{FILE}?id=4&amp;wsto&#10;ken={SECRET}">line feed reference</a>',
        f'<a href="{FILE}?id=4&amp;ws%09token={SECRET}">percent tab</a>',
        f'<a href="{FILE}?id=4&amp;ws\ttoken={SECRET}">raw tab</a>',
        f'<a href="{FILE}?id=4&amp;ws\r\ntoken={SECRET}">raw line break</a>',
        f'<a href="{FILE}?id=4\n&amp;wstoken={SECRET}">break before the separator</a>',
        f'<a href="{FILE}?id=4&amp;to&#13;ken={SECRET}">carriage return</a>',
        # A quote inside a quoted value cuts the HTML's runs, not the URL.
        f'<a href="{FILE}?foo\'token={SECRET}">apostrophe in the name</a>',
        f'<a href="{FILE}?\'wstoken={SECRET}">apostrophe before the name</a>',
        f"<a href='{FILE}?x=\"&amp;token={SECRET}'>quote before the separator</a>",
        f'<a href="{FILE}?x=`token={SECRET}">backtick</a>',
        # A quote inside the value itself.
        f'<a href="{FILE}?token=\'{SECRET}">apostrophe in the value</a>',
        f"<a href='{FILE}?token=\"{SECRET}'>quote in the value</a>",
        f'<a href="{FILE}?token=`{SECRET}">backtick in the value</a>',
        f'<a href="{FILE}?token=&#39;{SECRET}">referenced apostrophe in the value</a>',
        f'<a href="https://m/tokenpluginfile.php/\'{SECRET}/9/a.pdf">apostrophe in the key</a>',
        f'<a title="x > y" href="{FILE}?token={SECRET}">angle bracket before</a>',
        f'<p>Copy {FILE}?token=\'{SECRET} from the text.</p>',
        f'<p>Copy "{FILE}?token={SECRET}" from the text.</p>',
        # Whitespace that decoding brings into a name, a value or a key.
        f'<a href="{FILE}?token=%20{SECRET}">space in the value</a>',
        f'<a href="{FILE}?token= {SECRET}">raw space in a quoted value</a>',
        f'<p>Copy {FILE}?token=%20{SECRET} from the text.</p>',
        f'<a href="{FILE}?token%20={SECRET}">space before the equals sign</a>',
        f'<a href="https://m/tokenpluginfile.php/%20{SECRET}/9/a.pdf">space in the key</a>',
        # A browser reads a backslash in an https path as a slash.
        f'<a href="https://m/tokenpluginfile.php\\{SECRET}\\9\\a.pdf">backslashes</a>',
        f'<a href="https://m/tokenpluginfile.php%5C{SECRET}%5C9%5Ca.pdf">encoded backslashes</a>',
    ],
)
def test_no_token_survives(html: str) -> None:
    scrubbed = scrub_html(html)
    assert SECRET not in scrubbed
    assert SECRET[1:] not in scrubbed


def test_what_is_left_still_links_to_moodle() -> None:
    assert scrub_html(f'<img src="{FILE}?forcedownload=1&amp;token={SECRET}">') == (
        f'<img src="{FILE}?forcedownload=1">'
    )
    assert scrub_html(f'<img src="{FILE}?token={SECRET}&amp;forcedownload=1">') == (
        f'<img src="{FILE}?forcedownload=1">'
    )
    assert scrub_html(f'<a href="{FILE}?a=1&amp;wstoken={SECRET}&amp;b=2">x</a>') == (
        f'<a href="{FILE}?a=1&amp;b=2">x</a>'
    )
    assert scrub_html(
        f'<a href="https://m/tokenpluginfile.php/{SECRET}/9/a.pdf">a</a>'
    ) == '<a href="https://m/pluginfile.php/9/a.pdf">a</a>'
    assert scrub_html(
        f'<a href="https://m/tokenpluginfile.php\\{SECRET}\\9\\a.pdf">a</a>'
    ) == '<a href="https://m/pluginfile.php/9\\a.pdf">a</a>'


def test_html_with_no_token_is_served_byte_for_byte() -> None:
    for html in (
        None,
        "",
        "<p>Due Friday &amp; bring %20 notes</p>",
        f'<img src="{FILE}?forcedownload=1">',
        '<a href="https://m/x?token_type=bearer">a</a>',
        "<p>&amp;amp;amp; nested but no secret</p>",
    ):
        assert scrub_html(html) == html


def test_a_deep_encoding_without_a_token_is_kept() -> None:
    for text in (
        "https://m/files/%2525252520notes.pdf",
        "https://m/files/" + "%25" * 12 + "20notes.pdf",
    ):
        assert scrub_url(text) == text
        html = f'<a href="{text}">notes</a>'
        assert scrub_html(html) == html


def test_a_deep_encoding_with_a_token_is_read() -> None:
    html = f'<a href="{FILE}?' + "%25" * 12 + f'74oken={SECRET}">a</a>'
    assert SECRET not in scrub_html(html)


def test_an_encoding_too_deep_to_read_is_dropped() -> None:
    # Nested, one level a round: %252574 is %2574 and then %74.
    deep = "%" + "25" * 40 + "74oken"
    html = f'<a href="{FILE}?{deep}={SECRET}">a</a><p>kept</p>'
    assert scrub_html(html) == '<a href="">a</a><p>kept</p>'
    assert scrub_url(f"{FILE}?{deep}={SECRET}") == ""


def test_tags_are_read_as_a_browser_reads_them() -> None:
    # An unclosed tag runs to the end, a quote opens a value only after `=`,
    # and a `>` inside a quoted value does not end the tag.
    assert SECRET not in scrub_html(f'<a title="a > b" href="{FILE}?token={SECRET}">')
    assert SECRET not in scrub_html(f'<a x"y href="{FILE}?token=\'{SECRET}">')
    assert SECRET not in scrub_html(f"<a href='{FILE}?token={SECRET}")
    assert scrub_html(f'<a href="{FILE}?token={SECRET}"/>') == f'<a href="{FILE}?"/>'
    assert scrub_html(f"<a href = '{FILE}?token={SECRET}' >") == f'<a href = "{FILE}?" >'
    # An attribute named for a token loses its value.
    assert scrub_html(f'<img data-token="{SECRET}" src="{FILE}">') == (
        f'<img data-token="" src="{FILE}">'
    )
    assert scrub_html(f"<img WsToken={SECRET} src={FILE}>") == f'<img WsToken="" src={FILE}>'
    # A token in a tag's name, or between its values, takes the tag with it.
    assert scrub_html(f"<p>a<img?token={SECRET} src=x>b</p>") == "<p>ab</p>"
    assert scrub_html(f'<p>a<img src=x /tokenpluginfile.php/{SECRET}/>b</p>') == "<p>ab</p>"
    assert scrub_html(f"<p>a<img tokenpluginfile.php\\{SECRET}=1>b</p>") == "<p>ab</p>"


@pytest.mark.parametrize(
    "html",
    [
        f"https://m/x?<b>token=</b>{SECRET}",
        f"<p>https://m/x?to<b></b>ken={SECRET}</p>",
        f"<p>token=<span>{SECRET}</span></p>",
        f"<p>ws<i>token</i>={SECRET}</p>",
        f"<p>https://m/x?<b>tokenpluginfile.php/</b>{SECRET}/9/a.pdf</p>",
        f"<p>token=<br>{SECRET}</p>",
        f"<p>token=</p><p>{SECRET}</p>",
    ],
)
def test_markup_between_a_token_and_its_value_hides_nothing(html: str) -> None:
    """A browser shows the text on both sides of a tag as one: a token cut by
    markup is read as one, and its value goes with it."""
    assert SECRET not in scrub_html(html)


def test_markup_without_a_token_keeps_its_text_and_tags() -> None:
    html = f'<p>Read <b>this</b> first.</p><a href="{FILE}?token={SECRET}">a</a>'
    assert scrub_html(html) == f'<p>Read <b>this</b> first.</p><a href="{FILE}?">a</a>'


def test_only_the_tags_and_text_with_a_token_change() -> None:
    other = "<IMG  SRC = 'https://m/a.png' ALT=x >"
    html = f'{other}<a class=link href="{FILE}?token={SECRET}" title="&quot;t&quot;">a</a>'
    assert scrub_html(html) == (
        f'{other}<a class=link href="{FILE}?" title="&quot;t&quot;">a</a>'
    )


def test_a_scrubbed_run_cannot_break_out_of_its_attribute() -> None:
    scrubbed = scrub_html(f'<a href="{FILE}?x=%22%3E%3Cscript%3E&amp;token={SECRET}">a</a>')
    assert "<script>" not in scrubbed
    assert SECRET not in scrubbed


def test_urls_and_assignments() -> None:
    assert scrub_url(f"https://m/mod/assign/view.php?id=4&wstoken={SECRET}") == (
        "https://m/mod/assign/view.php?id=4"
    )
    assert scrub_url("https://m/mod/assign/view.php?id=4") == "https://m/mod/assign/view.php?id=4"
    assert scrub_url(None) is None
    row = {"id": 1, "intro_html": f'<a href="{FILE}?token={SECRET}">a</a>', "moodle_url": None}
    assert scrub_assignment(row) == {**row, "intro_html": f'<a href="{FILE}?">a</a>'}


def test_a_long_field_takes_linear_time() -> None:
    """The scrub runs on the event loop: a long intro must not stall it."""
    import time

    for html in (
        '<a href="' + "x" * 200_000 + f'&token={SECRET}">a</a>',
        "<p>" + "x" * 200_000 + f" ?&token={SECRET}</p>",
        f"{FILE}?" + "a=1&" * 50_000 + f"token={SECRET}",
        "<a x=y " * 20_000 + f'<a href="{FILE}?token={SECRET}">',
        '<a x="' * 20_000 + f"token={SECRET}",
        # Long gaps inside one tag: a long attribute name, long whitespace,
        # many names without values, all before a value.
        "<a " + "A" * 200_000 + f' x=1 href="{FILE}?token={SECRET}">',
        "<a x=1" + " " * 200_000 + f'y=2 href="{FILE}?token={SECRET}">',
        "<a" + " b" * 100_000 + f' href="{FILE}?token={SECRET}">',
        "<a href" + " " * 100_000 + "=" + " " * 100_000 + f'"{FILE}?token={SECRET}">',
    ):
        started = time.perf_counter()
        scrubbed = scrub_html(html)
        assert time.perf_counter() - started < 1.0
        assert SECRET not in scrubbed


INVISIBLE = {
    "zero width space": "​",
    "soft hyphen": "­",
    "word joiner": "⁠",
    "zero width joiner": "‍",
    "zero width non-joiner": "‌",
    "byte order mark": "﻿",
}


@pytest.mark.parametrize("name", INVISIBLE)
@pytest.mark.parametrize("written", ["raw", "decimal reference", "hex reference", "percent"])
@pytest.mark.parametrize("where", ["name", "value", "separator"])
def test_invisible_characters_hide_no_token(name: str, written: str, where: str) -> None:
    char = INVISIBLE[name]
    mark = {
        "raw": char,
        "decimal reference": f"&#{ord(char)};",
        "hex reference": f"&#x{ord(char):x};",
        "percent": "".join(f"%{b:02X}" for b in char.encode()),
    }[written]
    query = {
        "name": f"to{mark}ken={SECRET}",
        "value": f"token={SECRET[:8]}{mark}{SECRET[8:]}",
        "separator": f"token{mark}={SECRET}",
    }[where]
    for html in (f'<a href="{FILE}?{query}">a</a>', f"<p>See {FILE}?{query} here.</p>"):
        scrubbed = scrub_html(html)
        assert SECRET not in scrubbed, (name, written, where)
        assert SECRET[8:] not in scrubbed, (name, written, where)
