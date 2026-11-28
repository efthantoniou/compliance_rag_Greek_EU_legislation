from agent.ingestion.eurlex.parse import html_to_text

XHTML = """<html><body>
<table><tr><td>L 242/15</td></tr></table>
<hr class="oj-separator"/>
<div class="eli-container">
  <div class="eli-main-title"><p class="oj-doc-ti">ΟΔΗΓΙΑ 2009/122/ΕΚ</p>
    <p class="oj-doc-ti">της 14ης Σεπτεμβρίου 2009</p></div>
  <div class="eli-subdivision"><p class="oj-normal">την πρόταση της Επιτροπής<span
    class="oj-super oj-note-tag">(1)</span>, εκπομπές CO<sub>2</sub><br/>και «όρος»:</p></div>
  <div class="eli-subdivision"><p class="oj-ti-art">Άρθρο 1</p>
    <table><tr><td><p>α)</p></td><td><p>κείμενο   άρθρου</p></td></tr></table></div>
  <div class="oj-final"><p class="oj-normal">Βρυξέλλες, 14 Σεπτεμβρίου 2009.</p>
    <div class="oj-signatory"><p>Για την Επιτροπή</p></div></div>
  <hr class="oj-note"/><p class="oj-note">(1) ΕΕ L 19 της 23.1.2009, σ. 29.</p>
</div>
<hr class="oj-doc-sep"/>
<div id="L_2009242EL.01001501"><p class="oj-doc-ti">ΠΑΡΑΡΤΗΜΑ</p></div>
</body></html>"""

OLD_HTML = """<html><body><div id="banner">EUR-Lex</div>
<div id="TexteOnly"><p><txt_te>
<p>Οδηγία 76/160/ΕΟΚ του Συμβουλίου</p><p></p>
<p>Άρθρο 1</p><p>Κείμενο.</p>
<p>Λουξεμβούργο, 8 Δεκεμβρίου 1975.</p>
<p>Για το Συμβούλιο</p>
<p>ΠΑΡΑΡΤΗΜΑ</p><p>(1) ΕΕ C 128 της 9.6.1975.</p>
</txt_te></p></div></body></html>"""


def test_xhtml_keeps_act_drops_annex_notes_and_signatories():
    assert html_to_text(XHTML) == "\n".join([
        "ΟΔΗΓΙΑ 2009/122/ΕΚ",
        "της 14ης Σεπτεμβρίου 2009",
        "την πρόταση της Επιτροπής(1), εκπομπές CO2 και «όρος»:",
        "Άρθρο 1",
        "α)",
        "κείμενο άρθρου",
        "Βρυξέλλες, 14 Σεπτεμβρίου 2009.",
    ])


def test_old_html_cuts_at_signature_line():
    assert html_to_text(OLD_HTML) == "\n".join([
        "Οδηγία 76/160/ΕΟΚ του Συμβουλίου",
        "Άρθρο 1",
        "Κείμενο.",
        "Λουξεμβούργο, 8 Δεκεμβρίου 1975.",
    ])


def test_old_html_without_signature_keeps_everything():
    html = '<html><body><div id="TexteOnly"><p>Ένα</p><p>Δύο</p></div></body></html>'
    assert html_to_text(html) == "Ένα\nΔύο"


def test_page_without_act_body_is_empty():
    assert html_to_text("<html><body><p>Σφάλμα</p></body></html>") == ""


def test_formex_xhtml_without_containers_uses_body_without_header_table():
    html = (
        "<html><body><table><tr><td><p class='hd-date'>13.1.2010</p></td>"
        "<td><p class='hd-ti'>Επίσημη Εφημερίδα της Ευρωπαϊκής Ένωσης</p></td></tr></table>"
        "<hr class='separator'/><p class='doc-ti'>ΑΠΟΦΑΣΗ 2010/16/ΚΕΠΠΑ</p>"
        "<p class='normal'>Άρθρο 1</p><p class='final'>Έγινε στις Βρυξέλλες, 30 Νοεμβρίου 2009.</p>"
        "<p class='signatory'>Για το Συμβούλιο</p><p class='note'>(1) ΕΕ L 1.</p></body></html>"
    )
    assert html_to_text(html).split("\n") == [
        "ΑΠΟΦΑΣΗ 2010/16/ΚΕΠΠΑ",
        "Άρθρο 1",
        "Έγινε στις Βρυξέλλες, 30 Νοεμβρίου 2009.",
    ]
