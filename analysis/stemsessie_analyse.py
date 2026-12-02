"""Analyseert een voorleessessie met een echte stem: segmenteren, uitlijnen, WER en regelboom.

Opzet van zo'n sessie. De spreker leest de corpuszinnen voor vanaf een scherm terwijl er
doorlopend over alle zes kanalen wordt opgenomen, met een stilte tussen de zinnen. Achteraf wordt
op die stiltes geknipt. De stilte vlak voor elke zin is de ruismeting, in hetzelfde bestand en bij
dezelfde versterking als de spraak erna.

WAAROM ER EEN UITLIJNSTAP IS. Knippen op stiltes levert soms meer stukken op dan er zinnen zijn:
een valse start, een kuch, een stoel die schuift. Worden de segmenten dan simpelweg op volgorde
aan de zinnen gekoppeld, dan schuift alles vanaf dat punt een plaats op en wordt elke transcriptie
met de verkeerde referentie vergeleken. Dat is op 2 december 2026 ook daadwerkelijk misgegaan: de
eerste berekening gaf 72 procent WER voor normale spraak, slechter dan fluisteren, wat niet
geloofwaardig was. Oorzaak was een valse start van een halve seconde bij zin 11.

De uitlijning hieronder zoekt met dynamisch programmeren de goedkoopste toewijzing waarin elke zin
precies een segment krijgt, in volgorde, en overtollige segmenten mogen vervallen. Daarmee kwam de
meting uit op 46,68 procent voor fluisteren en 29,86 procent voor normaal spreken.

Uitkomsten van 2 december 2026, een spreker, 1,0 meter, twintig zinnen per stijl:

  stijl          marge boven ruis    WER      mediaan
  gefluisterd          6,47 dB     46,68 %    36,7 %
  normaal             12,98 dB     29,86 %    25,0 %
  emotioneel          13,17 dB     42,06 %    41,4 %

Emotioneel spreken heeft dezelfde marge als normaal maar scoort twaalf punten slechter. Luidheid
verklaart het verschil dus niet; de manier van spreken doet dat wel.

Gebruik:
    py -3.12 analysis/stemsessie_analyse.py "D:/Loods WP3/stemsessie_02dec"
"""

from __future__ import annotations

import csv
import pathlib
import re
import sys
import wave

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from dialogue.dialogue_engine import REGELBOOM_NACHTZORG, besluit

SR, KANALEN, RUW = 16000, 6, (1, 2, 3, 4)
VENSTER = 0.05        # analysevenster voor de segmentatie
MARGE_DB = 6.0        # spraak = meer dan dit boven de ruisvloer
MIN_DUUR = 0.5        # korter telt niet als zin
GAT = 1.5             # stiltes korter dan dit verbinden een zin
RUIS_VOOR = 2.0       # seconden ruis vlak voor de zin
OVERSLAAN = 100.0     # kosten om een segment te laten vervallen bij het uitlijnen

# Welke opname bij welke zinnenlijst en spreekstijl hoort.
RUNS = (
    ("gefluisterd_d10", "bron_T2.2.csv", "gefluisterd", "gefluisterd"),
    ("normaal_d10", "bron_T2.2.csv", "gefluisterd", "normaal"),
    ("emotioneel_d10", "bron_T2.2.csv", "gefluisterd", "emotioneel"),
    ("intentlijst_d10", "bron_intentlijst_aanvulling.csv", None, "gefluisterd"),
)


def db(x: np.ndarray) -> float:
    r = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    return -999.0 if r <= 0 else 20 * np.log10(r / 32768.0)


def woorden(t: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]", "", t.lower().replace("-", " ")).split()


def wer(ref: str, hyp: str) -> float:
    r, h = woorden(ref), woorden(hyp)
    d = np.zeros((len(r) + 1, len(h) + 1), dtype=np.int32)
    d[:, 0] = np.arange(len(r) + 1)
    d[0, :] = np.arange(len(h) + 1)
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            d[i, j] = min(d[i - 1, j] + 1, d[i, j - 1] + 1,
                          d[i - 1, j - 1] + (r[i - 1] != h[j - 1]))
    return d[len(r), len(h)] / max(len(r), 1) * 100


def segmenteer(x: np.ndarray) -> tuple[list[tuple[float, float]], float]:
    """Vindt de zinnen op de ruwe microfoons, want die kennen geen volumeregeling."""
    ruw = x[:, list(RUW)].astype(np.float64).mean(axis=1)
    n = int(VENSTER * SR)
    k = len(ruw) // n
    niveau = 20 * np.log10(
        np.maximum(np.sqrt((ruw[:k * n].reshape(k, n) ** 2).mean(axis=1)), 1) / 32768)
    stil = float(np.median(niveau[:int(15 / VENSTER)]))
    actief = niveau > stil + MARGE_DB
    uit: list[tuple[float, float]] = []
    start = laatste = None
    for i, a in enumerate(actief):
        if a:
            if start is None:
                start = i
            laatste = i
        elif start is not None and (i - laatste) * VENSTER > GAT:
            if (laatste - start) * VENSTER >= MIN_DUUR:
                uit.append((start * VENSTER, (laatste + 1) * VENSTER))
            start = None
    if start is not None and (laatste - start) * VENSTER >= MIN_DUUR:
        uit.append((start * VENSTER, (laatste + 1) * VENSTER))
    return uit, stil


def lijn_uit(hyps: list[str], refs: list[str]) -> dict[int, int]:
    """Koppelt zinnen aan segmenten met de laagste totale WER; extra segmenten vervallen.

    Geeft {zin-index: segment-index}. Elke zin krijgt precies een segment en de volgorde blijft
    behouden, want de spreker leest de lijst van boven naar beneden.
    """
    S, Z = len(hyps), len(refs)
    kost = np.full((S + 1, Z + 1), np.inf)
    keuze = np.zeros((S + 1, Z + 1), dtype=np.int8)
    kost[0, 0] = 0.0
    for i in range(1, S + 1):
        kost[i, 0] = i * OVERSLAAN
        keuze[i, 0] = 1
    for i in range(1, S + 1):
        for j in range(1, min(i, Z) + 1):
            over = kost[i - 1, j] + OVERSLAAN
            match = kost[i - 1, j - 1] + wer(refs[j - 1], hyps[i - 1])
            if match <= over:
                kost[i, j], keuze[i, j] = match, 2
            else:
                kost[i, j], keuze[i, j] = over, 1
    paren: dict[int, int] = {}
    i, j = S, Z
    while i > 0 and j > 0:
        if keuze[i, j] == 2:
            paren[j - 1] = i - 1
            i -= 1
            j -= 1
        else:
            i -= 1
    return paren


def main() -> None:
    map_ = pathlib.Path(sys.argv[1] if len(sys.argv) > 1
                        else r"D:\Loods WP3\stemsessie_02dec")
    corpus = pathlib.Path(__file__).resolve().parents[1] / "corpus"
    from faster_whisper import WhisperModel
    model = WhisperModel("small", device="cpu", compute_type="int8")

    alles: list[dict] = []
    for label, bestand, filter_cat, stijl in RUNS:
        pad = map_ / f"doorlopend_{label}.wav"
        if not pad.is_file():
            print(f"{label}: opname ontbreekt")
            continue
        with wave.open(str(pad)) as w:
            x = np.frombuffer(w.readframes(w.getnframes()),
                              dtype=np.int16).reshape(-1, KANALEN)
        segs, stil = segmenteer(x)
        with (corpus / bestand).open(newline="", encoding="utf-8") as fh:
            refs = [(r["uiting_id"], r["tekst"]) for r in csv.DictReader(fh)
                    if filter_cat is None or r["categorie"] == filter_cat]
        hyps = []
        for a, b in segs:
            audio = x[int(a * SR):int(b * SR), 0].astype(np.float32) / 32768.0
            hyps.append(" ".join(s.text.strip() for s in
                                 model.transcribe(audio, language="nl", beam_size=5,
                                                  vad_filter=False)[0]).strip())
        paren = lijn_uit(hyps, [t for _, t in refs])
        vervallen = sorted(set(range(len(segs))) - set(paren.values()))
        print(f"{label:17s} ruisvloer {stil:7.2f} dBFS   {len(segs)} segmenten, "
              f"{len(refs)} zinnen, vervallen: {vervallen or 'geen'}")
        for j, (uid, tekst) in enumerate(refs):
            if j not in paren:
                continue
            i = paren[j]
            a, b = segs[i]
            s0, s1 = int(a * SR), int(b * SR)
            r0 = max(0, int((a - RUIS_VOOR) * SR))
            spraak = {k: db(x[s0:s1, k]) for k in range(KANALEN)}
            ruis = {k: db(x[r0:s0, k]) for k in range(KANALEN)}
            alles.append({
                "stijl": stijl, "label": label, "uiting_id": uid, "tekst": tekst,
                "hyp": hyps[i], "wer": round(wer(tekst, hyps[i]), 2),
                "ruw_snr": round(float(np.mean([spraak[k] - ruis[k] for k in RUW])), 2),
                "k0_snr": round(spraak[0] - ruis[0], 2),
            })

    if not alles:
        return

    print()
    print(f"{'stijl':13s} {'n':>3s} {'WER gem.':>9s} {'mediaan':>8s} {'foutloos':>9s} "
          f"{'marge ruw':>10s}")
    print("-" * 60)
    for stijl in ("gefluisterd", "normaal", "emotioneel"):
        g = [r for r in alles if r["stijl"] == stijl and r["label"] != "intentlijst_d10"]
        if not g:
            continue
        f = [r["wer"] for r in g]
        print(f"{stijl:13s} {len(g):3d} {np.mean(f):8.2f} % {np.median(f):7.2f} % "
              f"{sum(1 for v in f if v == 0):4d}/{len(f):<4d} "
              f"{np.mean([r['ruw_snr'] for r in g]):8.2f} dB")

    print()
    print("NOODZINNEN PER STIJL - wat kiest de regelboom?")
    print("=" * 70)
    for stijl in ("gefluisterd", "normaal", "emotioneel"):
        nood = [r for r in alles if r["stijl"] == stijl
                and r["uiting_id"].startswith("N") and r["label"] != "intentlijst_d10"]
        uit = [besluit(r["hyp"], REGELBOOM_NACHTZORG).categorie for r in nood]
        fout = len(uit) - uit.count("noodsituatie") - uit.count("onbekend")
        print(f"  {stijl:13s} escaleert {uit.count('noodsituatie')}/{len(uit)}  "
              f"vraagt door {uit.count('onbekend')}  verkeerde actie {fout}")

    nieuw = [r for r in alles if r["label"] == "intentlijst_d10"]
    if nieuw:
        print()
        print("DE NIEUWE INTENTZINNEN - transcriptie naast foutloze tekst")
        print("=" * 92)
        geen_regel = 0
        for r in nieuw:
            op_hyp = besluit(r["hyp"], REGELBOOM_NACHTZORG).categorie if r["hyp"] else "(stil)"
            op_ref = besluit(r["tekst"], REGELBOOM_NACHTZORG).categorie
            geen_regel += op_ref == "onbekend"
            print(f"  {r['uiting_id']:6s} {r['wer']:5.0f}%  transcriptie -> {op_hyp:13s} "
                  f"foutloos -> {op_ref:13s} {r['tekst'][:40]}")
        print(f"\n  {geen_regel} van de {len(nieuw)} vallen op onbekend ook zonder "
              f"transcriptiefout: daar bestaat simpelweg nog geen regel voor.")

    log = map_ / "stemsessie_wer.csv"
    with log.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(alles[0]))
        w.writeheader()
        w.writerows(alles)
    print(f"\n{len(alles)} zinnen weggeschreven naar {log}")


if __name__ == "__main__":
    main()
