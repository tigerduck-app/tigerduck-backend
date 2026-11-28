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


def test_an_attribute_with_a_token_goes_and_its_tag_stays() -> None:
    """As the web's sanitizer drops it (docs/web-sessions.md, section 8)."""
    assert scrub_html(f'<img src="{FILE}?forcedownload=1&amp;token={SECRET}" alt="x">') == (
        '<img alt="x">'
    )
    assert scrub_html(f'<a href="{FILE}?a=1&amp;wstoken={SECRET}" title=t>x</a>') == (
        '<a title="t">x</a>'
    )
    assert scrub_html(f'<a href="https://m/tokenpluginfile.php/{SECRET}/9/a.pdf">a</a>') == "<a>a</a>"
    assert scrub_html(f'<img src="https://m/tokenpluginfile.php\\{SECRET}\\9\\a.png"/>') == "<img/>"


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
    assert scrub_html(html) == "<a>a</a><p>kept</p>"
    assert scrub_url(f"{FILE}?{deep}={SECRET}") is None


def test_tags_are_read_as_a_browser_reads_them() -> None:
    # An unclosed tag runs to the end, a quote opens a value only after `=`,
    # and a `>` inside a quoted value does not end the tag.
    assert SECRET not in scrub_html(f'<a title="a > b" href="{FILE}?token={SECRET}">')
    assert SECRET not in scrub_html(f'<a x"y href="{FILE}?token=\'{SECRET}">')
    assert SECRET not in scrub_html(f"<a href='{FILE}?token={SECRET}")
    assert scrub_html(f'<a href="{FILE}?token={SECRET}"/>') == "<a/>"
    assert scrub_html(f"<a href = '{FILE}?token={SECRET}' >") == "<a>"
    # An attribute named for a token goes.
    assert scrub_html(f'<img data-token="{SECRET}" src="{FILE}">') == f'<img src="{FILE}">'
    assert scrub_html(f"<img WsToken={SECRET} src={FILE}>") == f'<img src="{FILE}">'
    # A token in a tag's name, or between its values, takes the tag with it.
    assert scrub_html(f"<p>a<img?token={SECRET} src=x>b</p>") == "<p>ab</p>"
    assert scrub_html(f'<p>a<img src=x /tokenpluginfile.php/{SECRET}/>b</p>') == "<p>ab</p>"
    # One whose attribute name carries it loses the attribute.
    assert scrub_html(f"<p>a<img tokenpluginfile.php\\{SECRET}=1>b</p>") == "<p>a<img>b</p>"


@pytest.mark.parametrize(
    "html",
    [
        f"https://m/x?<b>token=</b>{SECRET}",
        f"<p>https://m/x?to<b></b>ken={SECRET}</p>",
        f"<p>token=<span>{SECRET}</span></p>",
        f"<p>ws<i>token</i>={SECRET}</p>",
        f"<p>https://m/x?<b>tokenpluginfile.php/</b>{SECRET}/9/a.pdf</p>",
    ],
)
def test_markup_between_a_token_and_its_value_hides_nothing(html: str) -> None:
    """A browser shows the text on both sides of a tag as one: a token cut by
    markup is read as one, and its value goes with it."""
    assert SECRET not in scrub_html(html)


def test_markup_without_a_token_keeps_its_text_and_tags() -> None:
    html = f'<p>Read <b>this</b> first.</p><a href="{FILE}?token={SECRET}">a</a>'
    assert scrub_html(html) == "<p>Read <b>this</b> first.</p><a>a</a>"


def test_a_block_ends_a_run() -> None:
    """A browser shows a block's text apart from the next block's: a token's
    value never reaches into the next block (ruled 2026-11-29)."""
    assert scrub_html(f"<p>token=</p><p>{SECRET} due</p>") == f"<p></p><p>{SECRET} due</p>"
    assert scrub_html(f"<p>token=<br>{SECRET}</p>") == f"<p><br>{SECRET}</p>"
    assert scrub_html(f"<li>token={SECRET}</li><li>next</li>") == "<li></li><li>next</li>"


def test_only_the_tags_and_text_with_a_token_change() -> None:
    other = "<IMG  SRC = 'https://m/a.png' ALT=x >"
    html = f'{other}<a class=link href="{FILE}?token={SECRET}" title="&quot;t&quot;">a</a>'
    assert scrub_html(html) == f'{other}<a class="link" title="&quot;t&quot;">a</a>'


def test_a_scrubbed_run_cannot_break_out_of_its_attribute() -> None:
    scrubbed = scrub_html(f'<a href="{FILE}?x=%22%3E%3Cscript%3E&amp;token={SECRET}">a</a>')
    assert "<script>" not in scrubbed
    assert SECRET not in scrubbed


def test_urls_and_assignments() -> None:
    assert scrub_url(f"https://m/mod/assign/view.php?id=4&wstoken={SECRET}") is None
    assert scrub_url("https://m/mod/assign/view.php?id=4") == "https://m/mod/assign/view.php?id=4"
    assert scrub_url(None) is None
    row = {"id": 1, "intro_html": f'<a href="{FILE}?token={SECRET}">a</a>', "moodle_url": None}
    assert scrub_assignment(row) == {**row, "intro_html": "<a>a</a>"}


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


# --- Review r6: only the token goes, as the web's sanitizer has it ----------


def test_a_token_in_a_chinese_intro_takes_only_itself() -> None:
    html = (
        "<p>請參考附件：</p>\n"
        f'<p><a href="{FILE}?token={SECRET}">{FILE}?token={SECRET}</a></p>\n'
        "<p>繳交期限為下週五。</p>\n<ul><li>第一項</li></ul>"
    )
    assert scrub_html(html) == (
        "<p>請參考附件：</p>\n<p><a></a></p>\n<p>繳交期限為下週五。</p>\n<ul><li>第一項</li></ul>"
    )


def test_a_token_in_an_english_intro_takes_only_itself() -> None:
    html = (
        "<p>Link:</p>\n"
        f"<p>{FILE}?token={SECRET}</p>\n"
        '<p><img src="https://m/pic.png"></p>\n<p>Next</p>'
    )
    assert scrub_html(html) == (
        '<p>Link:</p>\n<p></p>\n<p><img src="https://m/pic.png"></p>\n<p>Next</p>'
    )
    # Inside a sentence: the URL's run goes, its words and spaces stay.
    assert scrub_html(f"<p>Open {FILE}?token={SECRET} first.</p>") == "<p>Open  first.</p>"


EMOJI = ("\U0001F468\u200d\U0001F469\u200d\U0001F467", "\U0001F3F4\U000E0067\U000E0062\U000E0073\U000E0063\U000E0074\U000E007F", "\u2764\ufe0f")


def test_emoji_beside_a_token_stay_whole() -> None:
    family, flag, heart = EMOJI
    html = (
        f"<p>看這裡 {family} {FILE}?token={SECRET} {flag} {heart}</p>"
        f'<p title="{family}{heart}">作業說明{family}</p>'
    )
    assert scrub_html(html) == (
        f"<p>看這裡 {family}  {flag} {heart}</p>"
        f'<p title="{family}{heart}">作業說明{family}</p>'
    )


@pytest.mark.parametrize(
    "html",
    [
        f'<p>https://m/x?tok<a title="x>y">en={SECRET}</a></p>',
        f"<p>https://m/x?tok<span data-x='>'>en={SECRET}</span></p>",
        f"<p>https://m/x?tok<!---->en={SECRET}</p>",
        f"<p>https://m/x?token<!-- -->={SECRET}</p>",
        f"<p>https://m/x?tok<?x>en={SECRET}</p>",
        f"<p>https://m/x?tok</ >en={SECRET}</p>",
        f"<p>https://m/x?tok<![CDATA[]]>en={SECRET}</p>",
        f"<p>https://m/x?token=<!-- -->{SECRET}</p>",
    ],
)
def test_crafted_markup_splits_no_token(html: str) -> None:
    assert SECRET not in scrub_html(html)


def test_markup_that_carries_a_token_goes_whole() -> None:
    assert scrub_html(f"<p>a<!-- {FILE}?token={SECRET} -->b</p>") == "<p>ab</p>"
    assert scrub_html(f'<p>a</p x="?token={SECRET}"><p>b</p>') == "<p>a<p>b</p>"
    assert scrub_html(f'<p>a</p><a href="{FILE}?token={SECRET}') == "<p>a</p>"


IGNORABLE = {
    "combining grapheme joiner": "\u034f",
    "variation selector 16": "\ufe0f",
    "variation selector 17": "\U000e0100",
    "Mongolian free variation selector": "\u180b",
    "Hangul choseong filler": "\u115f",
    "Hangul filler": "\u3164",
    "Khmer inherent vowel": "\u17b4",
    "halfwidth Hangul filler": "\uffa0",
}


@pytest.mark.parametrize("name", IGNORABLE)
@pytest.mark.parametrize("where", ["name", "separator", "value"])
@pytest.mark.parametrize("context", ["text", "attribute"])
def test_default_ignorable_characters_hide_no_token(name: str, where: str, context: str) -> None:
    char = IGNORABLE[name]
    query = {
        "name": f"to{char}ken={SECRET}",
        "separator": f"token{char}={SECRET}",
        "value": f"token={SECRET[:8]}{char}{SECRET[8:]}",
    }[where]
    html = f'<a href="{FILE}?{query}">a</a>' if context == "attribute" else f"<p>{FILE}?{query}</p>"
    scrubbed = scrub_html(html)
    assert SECRET[8:] not in scrubbed, (name, where, context)


def test_a_field_of_tokens_between_ideographic_spaces_is_quick() -> None:
    """Review r6 measured 1.38 s for a megabyte of this."""
    import time

    for repeats in (16_000, 4_000):
        html = ("token" + "\u3000" * 59) * repeats + f"token={SECRET}"
        started = time.perf_counter()
        scrubbed = scrub_html(html)
        assert time.perf_counter() - started < 0.5
        # A megabyte is past the read's bound and served as null; a quarter
        # of one is read.
        assert scrubbed is None if len(html) > 256 * 1024 else SECRET not in scrubbed


def test_a_tag_whose_name_carries_a_token_goes_even_when_an_attribute_does() -> None:
    assert scrub_html(f'<p>a<img?token={SECRET} src="{FILE}?token=x">b</p>') == "<p>ab</p>"


def test_a_token_written_as_references_in_the_text_goes_whole() -> None:
    import html as html_module

    value = "".join(f"&#{ord(c)};" for c in SECRET)
    scrubbed = scrub_html(f"<p>See {FILE}?t&#111;ken={value} now</p>")
    assert SECRET not in html_module.unescape(scrubbed)
    assert scrubbed == "<p>See  now</p>"


# --- Review r7 -----------------------------------------------------------------


def _live(html: str):
    """What a browser builds of `html` (Lexbor, a WHATWG parser): its
    elements, and each attribute with its value."""
    from collections import Counter

    from selectolax.lexbor import LexborHTMLParser

    tags, attributes = Counter(), Counter()
    for node in LexborHTMLParser(html).root.traverse():
        if not node.tag or node.tag.startswith(("-", "#", "_")):
            continue
        tags[node.tag] += 1
        for name, value in node.attributes.items():
            attributes[(node.tag, name, value)] += 1
    return tags, attributes


def _creates_nothing(before: str, after: str | None) -> bool:
    if after is None:
        return True
    tags_before, attributes_before = _live(before)
    tags_after, attributes_after = _live(after)
    return tags_after <= tags_before and attributes_after <= attributes_before


@pytest.mark.parametrize(
    "html",
    [
        f"<p><<!--x?token={SECRET}-->img src=1 onerror=alert(1)></p>",
        f"<p><<?x?token={SECRET}>img src=1 onerror=alert(1)></p>",
        f"<p><</b x=?token={SECRET}>img src=1 onerror=alert(1)></p>",
        f"<p><</ ?token={SECRET}>img src=1 onerror=alert(1)></p>",
        f"<p><<b?token={SECRET}>img src=1 onerror=alert(1)></p>",
        f"<p><<!--?token={SECRET}-->img src=1 onerror=alert(1)><!--?token={SECRET}--></p>",
        f'<a href="https://m/x?token={SECRET}" href="javascript:alert(1)">x</a>',
        f'<a HREF="https://m/x?token={SECRET}" href="javascript:alert(1)">x</a>',
        "<svg><style><a title=\"</style><img alt='a' "
        f"src='x?token={SECRET}'><img src=1 onerror=alert(1)>\"></a></style></svg>",
        "<math><style><a title=\"</style><img alt='a' "
        f"src='x?token={SECRET}'><img src=1 onerror=alert(1)>\"></a></style></math>",
        f"<p><style></sty</style>a ?token={SECRET} b<style>le><img src=1 onerror=alert(1)></style></p>",
    ],
)
def test_the_scrub_makes_nothing_live(html: str) -> None:
    """Removing what carries a token never turns inert markup into live
    markup: no element or attribute a browser did not see before."""
    scrubbed = scrub_html(html)
    assert _creates_nothing(html, scrubbed), scrubbed
    assert scrubbed is None or SECRET not in scrubbed


def test_a_token_in_raw_text_takes_its_element() -> None:
    html = f"<p>a</p><style>.x{{background:url(?token={SECRET})}}</style><p>b</p>"
    assert scrub_html(html) == "<p>a</p><p>b</p>"


def test_a_flood_without_a_token_is_quick_and_small() -> None:
    import time
    import tracemalloc

    for html in ("&" * 4_000_000, "<" * 4_000_000, "<b>x</b>" * 500_000):
        started = time.perf_counter()
        assert scrub_html(html) is html
        assert time.perf_counter() - started < 0.5
        tracemalloc.start()
        try:
            scrub_html(html)
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 16 * len(html), peak


def test_an_oversized_field_that_may_carry_a_token_is_served_null() -> None:
    from server.sync.token_scrub import MAX_SCRUB_CHARS

    assert MAX_SCRUB_CHARS == 256 * 1024
    big = "<p>" + "x " * MAX_SCRUB_CHARS + f"?token={SECRET}</p>"
    assert scrub_html(big) is None
    # Without a candidate it is served as stored, however long.
    plain = "<p>" + "x " * MAX_SCRUB_CHARS + "</p>"
    assert scrub_html(plain) is plain
    # A split candidate counts.
    split = "<p>" + "x " * MAX_SCRUB_CHARS + f"?tok<b></b>en={SECRET}</p>"
    assert scrub_html(split) is None


@pytest.mark.parametrize(
    "html",
    [
        '<p dir="ltr" style="text-align: left;">請參考附件&nbsp;<a href="https://moodle.ntust.edu.tw/pluginfile.php/1/mod_assign/intro/a.pdf">a.pdf</a></p>',
        "<ul><li>Read chapter 3<li>Answer the questions</ul><p>Due Friday, 23:59.</p>",
        "<table><tr><td>Week</td><td>Topic</td></tr><tr><td>1</td><td>Tokens &amp; sessions</td></tr></table>",
        "<p>Bring your student token card.</p><p>Stock items</p>",
        "<p>First</p><p>note: see <b>en</b> page</p>",
        "<script>var t = 1;</script><style>p{color:red}</style><p>x</p>",
    ],
)
def test_a_realistic_intro_without_a_token_is_served_as_stored(html: str) -> None:
    assert scrub_html(html) is html
