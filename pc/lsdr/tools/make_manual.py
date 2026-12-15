"""Manuale d'uso TornadoSDR (reportlab). Esegui: python tools/make_manual.py
Screenshot: docs/img/*.png (generati da tools/make_screenshots.py, sorgenti simulate)."""
import os, sys, re
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, Image, Table, TableStyle,
                                PageBreak, KeepTogether, ListFlowable, ListItem, NextPageTemplate)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

APP_NAME = "TornadoSDR"
APP_FILE = "TornadoSDR"
SUBTITLE = "Ricetrasmettitore SDR per LibreSDR (PL 0.6 / FW 0.19) - un'unica applicazione"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG = os.path.join(ROOT, "docs", "img")
OUT = os.path.join(ROOT, "docs", f"Manuale_{APP_FILE}.pdf")
APP_VERSION = "1.0.0"
try:
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', open(os.path.join(ROOT, "tornado_sdr.py"), encoding="utf-8").read())
    if m: APP_VERSION = m.group(1)
except Exception:
    pass

ORANGE = colors.HexColor("#ff8a1f"); DARK = colors.HexColor("#121417"); GREY = colors.HexColor("#5a6068")
LIGHT = colors.HexColor("#f3f4f6"); LINE = colors.HexColor("#d5d8dd")
FONT, FONTB, MONO = "Helvetica", "Helvetica-Bold", "Courier"
for d in ("/usr/share/fonts/truetype/dejavu", "C:/Windows/Fonts"):
    if os.path.exists(os.path.join(d, "DejaVuSans.ttf")):
        pdfmetrics.registerFont(TTFont("DV", os.path.join(d, "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DVB", os.path.join(d, "DejaVuSans-Bold.ttf")))
        FONT, FONTB = "DV", "DVB"; break
mp = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
if os.path.exists(mp):
    pdfmetrics.registerFont(TTFont("DVM", mp)); MONO = "DVM"

S = {
    "body": ParagraphStyle("body", fontName=FONT, fontSize=9.6, leading=13.6, textColor=colors.HexColor("#1c1f24"), spaceAfter=5),
    "h1": ParagraphStyle("h1", fontName=FONTB, fontSize=18, leading=22, textColor=DARK, spaceBefore=8, spaceAfter=8, keepWithNext=1),
    "h2": ParagraphStyle("h2", fontName=FONTB, fontSize=12.2, leading=16, textColor=ORANGE, spaceBefore=10, spaceAfter=4, keepWithNext=1),
    "cap": ParagraphStyle("cap", fontName=FONT, fontSize=8, leading=10.5, textColor=GREY, spaceAfter=8),
    "code": ParagraphStyle("code", fontName=MONO, fontSize=8.4, leading=11.2, backColor=LIGHT, borderPadding=(4, 5, 4, 5),
                           textColor=DARK, spaceBefore=3, spaceAfter=8, leftIndent=4, rightIndent=4),
    "note": ParagraphStyle("note", fontName=FONT, fontSize=9, leading=12.6, backColor=colors.HexColor("#fff4e6"),
                           borderColor=ORANGE, borderWidth=0.6, borderPadding=(5, 6, 5, 6), spaceBefore=4, spaceAfter=9,
                           textColor=colors.HexColor("#5a3300")),
    "cell": ParagraphStyle("cell", fontName=FONT, fontSize=8.7, leading=11.4),
    "cellb": ParagraphStyle("cellb", fontName=FONTB, fontSize=8.7, leading=11.4, textColor=colors.white),
    "toc": ParagraphStyle("toc", fontName=FONT, fontSize=10.4, leading=17, textColor=DARK),
}
P = lambda t, s="body": Paragraph(t, S[s])
def H1(t): return P(t, "h1")
def H2(t): return P(t, "h2")
def NOTE(t): return P("<b>Nota.</b> " + t, "note")
def WARN(t): return P("<b>Attenzione.</b> " + t, "note")
def CODE(t): return Paragraph(t.replace(" ", "&nbsp;").replace("\n", "<br/>"), S["code"])
def BUL(items): return ListFlowable([ListItem(P(i), leftIndent=12, bulletColor=ORANGE) for i in items], bulletType="bullet",
                                    start="•", leftIndent=12, bulletFontSize=9)
def TAB(rows, widths, head=True):
    data = [[Paragraph(c, S["cellb"] if (head and r == 0) else S["cell"]) for c in row] for r, row in enumerate(rows)]
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1 if head else 0)
    st = [("GRID", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
          ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
          ("ROWBACKGROUNDS", (0, 1 if head else 0), (-1, -1), [colors.white, LIGHT])]
    if head: st += [("BACKGROUND", (0, 0), (-1, 0), DARK)]
    t.setStyle(TableStyle(st)); return t
def FIG(name, caption, w=172):
    from PIL import Image as PI
    im = PI.open(os.path.join(IMG, name + ".png")); r = im.height / im.width
    return KeepTogether([Image(os.path.join(IMG, name + ".png"), width=w * mm, height=w * mm * r), P(caption, "cap")])

def page_deco(c, d):
    c.saveState()
    c.setFillColor(DARK); c.rect(0, A4[1] - 11 * mm, A4[0], 11 * mm, stroke=0, fill=1)
    c.setFillColor(ORANGE); c.rect(0, A4[1] - 11 * mm, 24 * mm, 11 * mm, stroke=0, fill=1)
    c.setFont(FONTB, 8.5); c.setFillColor(DARK); c.drawString(6 * mm, A4[1] - 7.2 * mm, "TORNADO")
    c.setFillColor(colors.white); c.setFont(FONT, 8.5)
    c.drawString(28 * mm, A4[1] - 7.2 * mm, f"{APP_NAME} - Manuale d'uso - v{APP_VERSION}")
    c.setFillColor(GREY); c.setFont(FONT, 8)
    c.drawString(18 * mm, 10 * mm, "Tornado Laboratori")
    c.drawRightString(A4[0] - 18 * mm, 10 * mm, f"pag. {d.page}")
    c.restoreState()

def cover(c, d):
    c.saveState()
    c.setFillColor(DARK); c.rect(0, 0, A4[0], A4[1], stroke=0, fill=1)
    c.setFillColor(ORANGE); c.rect(0, A4[1] * 0.46, A4[0], 3, stroke=0, fill=1)
    p = c.beginPath(); x0, y0 = 38 * mm, A4[1] * 0.62
    pts = [(0, 40), (22, 40), (12, 0), (46, 52), (24, 52), (34, 92)]
    p.moveTo(x0 + pts[0][0] * mm * .8, y0 + pts[0][1] * mm * .8)
    for x, y in pts[1:]: p.lineTo(x0 + x * mm * .8, y0 + y * mm * .8)
    p.close(); c.setFillColor(ORANGE); c.drawPath(p, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont(FONTB, 34); c.drawString(38 * mm, A4[1] * 0.38, APP_NAME)
    c.setFont(FONT, 14); c.setFillColor(ORANGE); c.drawString(38 * mm, A4[1] * 0.38 - 11 * mm, "Manuale d'uso")
    c.setFillColor(colors.HexColor("#c8ccd2")); c.setFont(FONT, 10.5)
    c.drawString(38 * mm, A4[1] * 0.38 - 24 * mm, SUBTITLE)
    c.drawString(38 * mm, A4[1] * 0.38 - 31 * mm, f"Versione {APP_VERSION}  -  Tornado Laboratori")
    c.restoreState()

doc = BaseDocTemplate(OUT, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=20 * mm, bottomMargin=17 * mm,
                      title=f"{APP_NAME} - Manuale d'uso", author="Tornado Laboratori")
fr = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="f")
doc.addPageTemplates([PageTemplate(id="cover", frames=[fr], onPage=cover), PageTemplate(id="body", frames=[fr], onPage=page_deco)])

E = [NextPageTemplate("body"), PageBreak()]
E += [H1("Indice"), P("1. Che cos'è<br/>2. Installazione e dipendenze<br/>3. Collegamento e primo avvio<br/>"
      "4. Menu e comandi comuni<br/>5. Ricevitore<br/>6. Analizzatore di spettro<br/>7. Scanner WiFi / Bluetooth LE<br/>"
      "8. Filtro FIR<br/>9. Sinottico<br/>10. Pannello RF della scheda (F9)<br/>11. Trasmettitore<br/>"
      "12. Risoluzione dei problemi<br/>13. Riferimenti rapidi", "toc"), PageBreak()]

# 1
E += [H1("1. Che cos'è"),
      P("TornadoSDR è l'applicazione per PC che comanda la LibreSDR con il firmware Tornado senza Linux "
        "(PL 0.6, FW 0.19). La scheda esegue solo logica programmabile e firmware bare-metal; il PC fa FFT, "
        "demodulazione e modulazione e dialoga con la scheda via Ethernet (UDP). L'interfaccia imita lo schermo dell'HP 9845C: "
        "fondo nero, otto colori puri, otto softkey in basso (F1-F8)."),
      BUL(["<b>Ricevitore</b>: AM, NFM, WFM, USB, LSB, CW, ADS-B, OOK 433 e digitale, con audio, squelch, registrazione WAV e I/Q.",
           "<b>Analizzatore di spettro</b> con cascata, marker, rivelatori, tracce A/B e persistenza.",
           "<b>Scanner WiFi / Bluetooth LE</b> sulla banda 2,4 GHz.",
           "<b>Filtro FIR</b>: progetto e scrittura dei coefficienti nella catena di decimazione della scheda.",
           "<b>Sinottico</b> della catena di ricezione con stato e saturazioni.",
           "<b>Trasmettitore</b> da memoria DDR: portante, AM, FM, SSB, OOK, FSK, PSK e file I/Q.",
           "<b>Pannello RF</b> (F9): banda analogica, guadagno e modo AGC dell'AD9363."]),
      FIG("01_menu", "Figura 1 - Menu principale di TornadoSDR."),
      NOTE("Gli screenshot di questo manuale sono stati ottenuti con sorgenti simulate (opzione --sim): "
           "servono a mostrare l'interfaccia, non misure reali. Le prestazioni su aria del trasmettitore non sono ancora state misurate.")]

# 2
E += [H1("2. Installazione e dipendenze"),
      TAB([["Componente", "A che serve", "Come si installa"],
           ["Python 3.10 o superiore", "Esecuzione dai sorgenti e build", "python.org; non serve se si usa l'installer."],
           ["PySide6, pyqtgraph, numpy, scipy, sounddevice", "Interfaccia, grafici, DSP, audio", "Automatico: build.bat crea .venv e installa requirements.txt."],
           ["Inno Setup 6", "Creazione dell'installer", "Automatico con installa_dipendenze.bat (winget o download)."],
           ["Driver", "Nessuno: la scheda parla Ethernet/UDP", "Imposta solo l'IP del PC (vedi capitolo 3)."]], [52, 52, 70]),
      P("Dai sorgenti, nella cartella pc\\lsdr:"),
      CODE("py -m venv .venv\n.venv\\Scripts\\pip install -r requirements.txt\n.venv\\Scripts\\python tornado_sdr.py"),
      P("Eseguibile e installer:"),
      CODE("build.bat            (cartella dist\\TornadoSDR + installer)\nbuild.bat onefile    (file unico)\nbuild.bat skipdeps   (salta il controllo dipendenze di sistema)"),
      P("L'installer include questo manuale. La prima build riuscita salva requirements.lock.txt: va conservato. "
        "Il build.bat è stato provato come processo PyInstaller su Linux, non ancora eseguito su Windows.")]

# 3
E += [H1("3. Collegamento e primo avvio"),
      TAB([["Voce", "Valore"],
           ["IP della scheda", "192.168.50.2"], ["IP del PC", "192.168.50.10, maschera 255.255.255.0"],
           ["Porta comandi UDP", "50000"], ["Flusso RX (scheda verso PC)", "50001"], ["Dati TX (PC verso scheda)", "50002"]], [70, 104]),
      P("Collega la scheda al PC con un cavo Ethernet diretto, assegna al PC l'IP fisso indicato e alimenta la scheda. "
        "Al primo avvio Windows può chiedere di consentire l'app nel firewall: consenti le reti private, altrimenti il flusso UDP non arriva."),
      CODE("py tornado_sdr.py                       (scheda reale)\npy tornado_sdr.py --ip 192.168.50.2         (IP diverso)\n"
           "py tornado_sdr.py --sim --fast              (sorgenti simulate)\npy tornado_sdr.py --open rx                 (apre subito un modulo: rx, sa, wifi, fir, syn, tx)"),
      P("La finestra mostra \"PL 0.6 / FW 0.19\" nell'intestazione e la versione dell'app nel titolo. "
        "Primo controllo consigliato: apri l'Analizzatore e verifica che lo spettro si aggiorni.")]

# 4
E += [H1("4. Menu e comandi comuni"),
      TAB([["Tasto", "Funzione"],
           ["F1 - F8", "Softkey del modulo aperto (nel menu: F1 Ricevitore, F2 Analizzatore, F3 WiFi/BLE, F4 Filtro FIR, F5 Sinottico, F6 Trasmettitore)"],
           ["F9", "Pannello RF della scheda (banda analogica, guadagno, modo AGC)"],
           ["F11", "Schermo intero"], ["F12", "Ritorno al menu principale"], ["Esc", "Annulla l'immissione in corso"],
           ["Su / Giù", "Ritocco fine del valore (nel Ricevitore: frequenza)"], ["PagSu / PagGiù", "Ritocco con il passo impostato"]], [36, 138]),
      P("I valori si inseriscono sulla riga di prompt in basso (simbolo >): scrivi il numero e premi Invio. "
        "Le impostazioni dei moduli sono salvate in %APPDATA%\\TornadoSDR_Ricevitore, LibreSDR_Analizzatore e TornadoSDR_Scanner24 (file settings.json). "
        "Registrazioni e salvataggi vanno in Documenti\\TornadoSDR.")]

# 5
E += [H1("5. Ricevitore"),
      FIG("02_ricevitore", "Figura 2 - Ricevitore (sorgente simulata)."),
      TAB([["Softkey", "Funzione"],
           ["FREQ", "Frequenza di sintonia"], ["MODO", "AM, NFM, WFM, USB, LSB, CW, ADS-B, 433 (OOK), DIGITALE"],
           ["BANDA", "Banda di ricezione"], ["AUDIO", "VOLUME, SQL (squelch), GUAD, AGC AUD, DEENF, TONO CW, MUTO"],
           ["DIGITALE", "MOD, BAUD, ROLLOFF, PRBS, CENTRO, FINE, REGISTRA"], ["REGISTRA", "AUDIO WAV, IQ SIGMF, STOP"],
           ["VISTA", "RIF, FINE, CENTRA, CRT"], ["PASSO", "Passo di sintonia per PagSu / PagGiù"]], [36, 138]),
      P("Modulazioni digitali disponibili: bpsk, qpsk, 8psk, 16qam, 64qam, 2fsk, 4fsk, gmsk, ook, 4ask. "
        "La registrazione I/Q è in formato SigMF (.sigmf-data e .sigmf-meta), l'audio in WAV; i file finiscono in Documenti\\TornadoSDR."),
      NOTE("Non è verificato su hardware se i demodulatori diano il risultato atteso con la SEMIBANDA inserita (frequenza di campionamento di ingresso diversa): "
           "il sinottico mostra lo stato reale della catena.")]

# 6
E += [H1("6. Analizzatore di spettro"),
      FIG("04_analizzatore", "Figura 3 - Analizzatore di spettro con cascata."),
      TAB([["Menu", "Contenuto"],
           ["CENTRO", "IMMETTI, CF -/+ SPAN/2, CF = MARKER"], ["SPAN", "IMMETTI, ZOOM, SPAN MAX, 1 MHz, 100 kHz"],
           ["RBW", "AUTO, x2, /2, finestra"], ["LIVELLO", "RIF, DB PER DIV, RIF AUTO"],
           ["TRACCIA", "Rivelatori peak, avg, logavg, sample, min; medie; persistenza; traccia B; pausa"],
           ["MARKER", "PICCO, PICCO TRACK, delta, MKR -> CENTRO, MKR -> RIF, OFF"],
           ["RX", "GAIN, AGC, RATE (15,36 / 20 / 30,72 / 38,4 MS/s)"],
           ["SISTEMA", "SALVA CSV / PNG, CRT, SCHERMO INTERO, FIR, SINOTTICO"]], [36, 138]),
      P("I livelli sono in dB rispetto al fondo scala (dBFS), non in dBm: la calibrazione in dBm richiede una misura con generatore di riferimento.")]

# 7
E += [H1("7. Scanner WiFi / Bluetooth LE"),
      FIG("05_wifi", "Figura 4 - Scanner 2,4 GHz: canali WiFi 1-13 e canali pubblicitari Bluetooth LE 37-39."),
      TAB([["Softkey", "Funzione"],
           ["PERM", "Permanenza per passo (5-500 ms)"], ["RIF", "Livello di riferimento"], ["GUAD", "Guadagno RX"],
           ["MAX HOLD", "Mantiene i massimi"], ["AZZERA", "Azzera massimi e statistiche"], ["PAUSA", "Ferma la scansione"],
           ["REGISTRA", "Registrazione"], ["SOGLIA", "Soglia di occupazione sopra il fondo"], ["Pagina 2: SALVA SPETTRO", "Salva in Documenti\\TornadoSDR (anche tasto S)"]], [48, 126]),
      P("Una spazzata completa copre 16 passi a 7,68 MS/s. La tabella dei canali riporta livello e occupazione, la sezione Bluetooth LE indica quali canali pubblicitari sono attivi.")]

# 8
E += [H1("8. Filtro FIR"),
      FIG("06_fir", "Figura 5 - Progetto del filtro FIR della catena di decimazione."),
      TAB([["Menu", "Contenuto"],
           ["PARAMETRI", "FS IN, R CIC, FPASS, FSTOP, ATT DB, ONDUL DB, GUADAGNO"],
           ["METODO", "REMEZ, MIN QUADRATI, KAISER, DROOP CIC, SEMIBANDA"],
           ["SCHEDA", "LEGGI, APPLICA, SOLO SCRIVI, STATO"], ["FILE", "SALVA JSON, CARICA JSON, SALVA REPORT"]], [36, 138]),
      WARN("APPLICA scrive i coefficienti nella logica programmabile durante il funzionamento: usalo con l'acquisizione in corso solo se serve il confronto immediato; "
           "SOLO SCRIVI carica i coefficienti senza abilitarli.")]

# 9
E += [H1("9. Sinottico"),
      FIG("07_sinottico", "Figura 6 - Sinottico della catena di ricezione."),
      TAB([["Softkey", "Funzione"],
           ["CATENA ON/OFF", "Abilita o esclude la catena di decimazione"], ["SEMIBANDA ON/OFF", "Inserisce o bypassa il filtro a semibanda (divisione per 2)"],
           ["R CIC", "Rapporto di decimazione del CIC"], ["AZZERA SAT", "Azzera i contatori di saturazione"],
           ["RILEGGI FIR", "Rilegge i coefficienti dalla scheda"], ["PANNELLO FIR", "Apre il modulo Filtro FIR"], ["CHIUDI", "Torna al menu"]], [48, 126]),
      P("Se la semibanda risulta esclusa non è un guasto: è un'impostazione, commutabile con il tasto dedicato.")]

# 10
E += [H1("10. Pannello RF della scheda (F9)"),
      FIG("03_pannello_rf", "Figura 7 - Pannello RF.", 120),
      TAB([["Softkey", "Funzione"],
           ["BANDA RF", "Banda analogica di ricezione (0,2-28 MHz)"], ["PRESET BW", "Valori predefiniti di banda"],
           ["MODO AGC", "Manuale, veloce, lento, ibrido (ciclo)"], ["GUAD DB", "Guadagno manuale 0-73 dB"],
           ["GUAD +5 / -5", "Ritocco del guadagno"], ["LEGGI", "Rilegge lo stato dell'AD9363"], ["INDIETRO", "Chiude il pannello"]], [48, 126]),
      NOTE("L'AD9363 non ha un preamplificatore commutabile: LNA e mixer sono interni e il guadagno totale va da 0 a 73 dB.")]

# 11
E += [H1("11. Trasmettitore"),
      FIG("08_trasmettitore", "Figura 8 - Trasmettitore (sorgente simulata, in trasmissione)."),
      WARN("Collega sempre un carico o un attenuatore adatto all'uscita TX. All'apertura del modulo il TX è spento e l'attenuazione è al massimo; "
           "la trasmissione parte solo con F7. L'attenuazione di default è 40 dB e i valori sotto 10 dB richiedono il suffisso \"!\" (esempio: 5!). "
           "Rispetta le norme sull'emissione radio: la trasmissione su antenna richiede la licenza e le bande consentite."),
      P("Il segnale è generato dal PC, inviato in UDP alla porta 50002, accumulato nel buffer DDR della scheda (256 MB) e riprodotto dal DMA nel DUC "
        "(CIC, FIR, semibanda e NCO) verso il convertitore. Con R = 16 e semibanda la frequenza di campionamento di ingresso è 0,96 MS/s."),
      TAB([["Softkey", "Funzione e limiti"],
           ["FREQ TX", "Frequenza portante, 70-6000 MHz"], ["ATTEN DB", "0-89,75 dB, passo 0,25; sotto 10 dB serve il suffisso !"],
           ["SEGNALE", "PORTANTE, AM, FM STRETTA, FM LARGA, SSB USB, SSB LSB; ALTRI: OOK, 2-FSK, BPSK, QPSK"],
           ["PARAMETRI", "OFFSET KHZ, TONO HZ, PROF AM %, DEV HZ, BAUD, R DUC (4-256), TESTO"],
           ["AMPIEZZA", "Livello digitale da -60 a 0 dBFS"], ["FILE CF32", "Riproduce un file complex64 (fino a 60 milioni di campioni)"],
           ["TRASMETTI (F7)", "Avvia la trasmissione"], ["TX OFF (F8)", "Ferma DMA e DUC e riporta l'attenuazione al massimo"]], [40, 134]),
      P("Frequenza, attenuazione e ampiezza si possono cambiare a trasmissione in corso; cambiando segnale o parametri la forma d'onda viene rigenerata. "
        "Chiudendo il modulo o l'applicazione il TX viene spento. I file I/Q si intendono campionati alla frequenza di ingresso del DUC (vedi sopra)."),
      NOTE("Il collaudo del trasmettitore è stato eseguito su scheda simulata e su una scheda finta con il vero driver TxDdr; "
           "le misure in aria (livello, purezza spettrale, deviazione) non sono ancora state fatte.")]

# 12
E += [H1("12. Risoluzione dei problemi"),
      TAB([["Sintomo", "Causa probabile", "Rimedio"],
           ["Nessun dato, spettro fermo", "IP del PC non impostato o firewall", "Imposta 192.168.50.10/24, consenti l'app nelle reti private, riavvia."],
           ["Impossibile connettersi", "Scheda spenta o cavo diverso", "Controlla il LED di rete; prova ping 192.168.50.2."],
           ["Il TX non trasmette", "Non premuto F7 oppure attenuazione al massimo", "Premi F7, riduci ATTEN DB (da 40 dB di default)."],
           ["Spettro con saturazioni", "Guadagno troppo alto", "Riduci GUAD DB nel pannello F9, controlla AZZERA SAT nel sinottico."],
           ["Nessun audio", "SQL troppo alto o MUTO attivo", "Abbassa SQL, controlla MUTO e il dispositivo audio di Windows."],
           ["Non trovo le registrazioni", "Cartella", "Sono in Documenti\\TornadoSDR."],
           ["build.bat fallisce", "Dipendenze o rete", "Apri build.log (ultime 25 righe a schermo) e installa_dipendenze.log."]], [42, 52, 80])]

# 13
E += [H1("13. Riferimenti rapidi"),
      TAB([["Elemento", "Dove"],
           ["Applicazione", "tornado_sdr.py (moduli lsdr_rx, lsdr_sa, lsdr_wifi, fir_panel, lsdr_syn, lsdr_tx, rf_panel)"],
           ["Strumenti da riga di comando", "qspi_prog.py (programmazione QSPI), tx_ddr.py, tx_mod.py"],
           ["Impostazioni", "%APPDATA%\\TornadoSDR_Ricevitore, LibreSDR_Analizzatore, TornadoSDR_Scanner24"],
           ["Registrazioni e salvataggi", "Documenti\\TornadoSDR"],
           ["Screenshot del manuale", "py tools\\make_screenshots.py (sorgenti simulate)"],
           ["Rigenerare il manuale", "py tools\\make_manual.py"]], [56, 118])]

# titolo + figura nello stesso blocco (evita titoli orfani a fondo pagina)
M = []
for it in E:
    if M and isinstance(it, KeepTogether) and isinstance(M[-1], Paragraph) and M[-1].style.name in ("h1", "h2"):
        it = KeepTogether([M.pop()] + list(it._content))
    M.append(it)
E = M
doc.build([Spacer(1, 1)] + E)
print("scritto", OUT)
