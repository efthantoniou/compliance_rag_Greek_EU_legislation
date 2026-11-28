"""Turn an act's EUR-Lex HTML into plain text shaped like MultiEURLEX's: one
line per block (title, recital, article paragraph...), annexes and footnotes
left out, ending at the place-and-date line of the signature."""

import re

from bs4 import BeautifulSoup, Tag

_BLOCKS = ["p", "td", "th", "li", "h1", "h2", "h3", "h4", "div"]

# "Βρυξέλλες, 14 Σεπτεμβρίου 2009." / "Λουξεμβούργο, 2 Ιουνίου 1976" — the line
# that closes the enacting terms, before signatories, annexes and footnotes.
_SIGNATURE_LINE = re.compile(
    r"^[Α-ΩΆ-Ώ][^\d,]{2,40},\s+(?:την\s+)?\d{1,2}(?:η|ης|ην)?\s+\S+\s+\d{4}\.?$"
)


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    container = _act_container(soup)
    if container is not None:
        # XHTML (about 2010 on): the act is the first top-level eli-container;
        # annexes are separate top-level divs after it, so they are already out.
        for unwanted in container.select(".oj-note, .oj-signatory, hr"):
            unwanted.decompose()
        return "\n".join(_blocks(container))
    texte = soup.find(id="TexteOnly")
    if texte is None:
        if soup.find(class_="doc-ti") is None:
            return ""
        # Formex-converted XHTML (one document of a multi-document act):
        # no container, a running-header table, then the act's paragraphs.
        texte = soup.body or soup
        for header in texte.select("[class^=hd-]"):
            (header.find_parent("table") or header).decompose()
    # Older HTML: one flat run of paragraphs with the signature, annexes and
    # footnotes all at the end; cut at the signature line.
    lines = list(_blocks(texte))
    for i, line in enumerate(lines):
        if _SIGNATURE_LINE.match(line):
            return "\n".join(lines[: i + 1])
    return "\n".join(lines)


def _act_container(soup: BeautifulSoup) -> Tag | None:
    body = soup.body or soup
    for child in body.find_all("div", recursive=False):
        if "eli-container" in (child.get("class") or []):
            return child
    return None


def _blocks(root: Tag):
    """Text of every innermost block element, whitespace collapsed."""
    for br in root.find_all("br"):
        br.replace_with(" ")
    for el in root.find_all(_BLOCKS):
        if el.find(_BLOCKS) is not None:
            continue
        # Join inline elements as rendered, without a separator: footnote
        # markers and subscripts are their own spans, and a space would turn
        # "CO<sub>2</sub>" into "CO 2" and "(1)," into "( 1 ) ,".
        text = " ".join(el.get_text().split())
        if text:
            yield text
