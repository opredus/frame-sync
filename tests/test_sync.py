"""Roda a sincronização nas mídias de teste e confere com o gabarito.

uso: python tests/test_sync.py <pasta_das_midias>
"""

import json
import os
import sys
import time
import xml.dom.minidom

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from framesync.media import probe  # noqa: E402
from framesync.sync import synchronize  # noqa: E402
from framesync.xmlexport import build_xml  # noqa: E402


def main(folder):
    truth = json.load(open(os.path.join(folder, "truth.json")))
    devices = {}
    zoom_rate = truth.pop("_zoom_rate", 1.0)
    for rel in truth:
        dev = os.path.dirname(rel) or os.path.splitext(rel)[0]
        devices.setdefault(dev, []).append(probe(os.path.join(folder, rel)))
    t = time.time()
    res = synchronize(list(devices.items()), lambda p, m: None)
    print(f"tempo: {time.time() - t:.1f}s")
    ref = next(c for c in res.clips if c.info.name == "ZOOM0001.wav")
    drifting = abs(zoom_rate - 1) * ref.info.duration >= 0.010
    print(f"mestre: {res.master_device} · drift detectado: {res.has_drift} (esperado: {drifting})")
    ok = res.has_drift == drifting
    if drifting:
        ppm_err = (ref.rate - zoom_rate) * 1e6
        print(f"relógio do gravador: {ref.rate:.7f} esperado {zoom_rate:.7f} (erro {ppm_err:.2f} ppm)"
              f" · drift no clipe: {ref.drift * 1000:.1f} ms · corrigível: {ref.correctable}")
        ok &= abs(ppm_err) < 3 and ref.correctable
    for c in res.clips:
        rel = next(k for k in truth if k.endswith(c.info.name))
        exp = truth[rel]
        if exp is None:
            good = not c.synced
            print(f"{c.info.name:20s} synced={c.synced} conf={c.confidence:.1f} esperado: não sincronizado -> {'OK' if good else 'FALHOU'}")
        else:
            got = c.start - ref.start
            err = (got - exp) * 1000
            good = c.synced and abs(err) < 10
            print(f"{c.info.name:20s} pos={got:8.3f}s esperado={exp:8.3f}s erro={err:6.1f}ms conf={c.confidence:.1f} {'OK' if good else 'FALHOU'}")
        ok &= good
    x = build_xml(res.placed(True), "Teste")
    xml.dom.minidom.parseString(x.encode())
    with open(os.path.join(folder, "teste.xml"), "w", encoding="utf-8") as fh:
        fh.write(x)
    print("XML válido:", os.path.join(folder, "teste.xml"))
    print("RESULTADO:", "PASSOU" if ok else "FALHOU")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main(sys.argv[1])
