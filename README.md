# TauFit

Aplikace pro hledání dvojhvězd s pulsujícími hvězdami (δ Scuti) metodou fázové modulace: data z **TESS** a **Kepleru** → Lombův–Scargleův periodogram a časová zpoždění pulsací (PM) → ruční revize → fit Keplerovy orbity (perioda, a₁ sin i / c, excentricita, funkce hmotnosti).

## Stažení a instalace

Hotové soubory jsou na stránce **[Releases](../../releases/latest)**. Python ani nic dalšího instalovat nemusíš.

| Systém | Soubor | Jak spustit |
|---|---|---|
| Windows 10/11 | `TauFit_Setup.exe` | Spusť a projdi instalací (bez práv správce). Pak v nabídce Start „TauFit“. |
| Linux (x86_64) | `TauFit-x86_64.AppImage` | Vlastnosti souboru → *Povolit spouštění* (nebo `chmod +x`), pak dvojklik. Sám se přidá do nabídky aplikací. |
| Linux bez FUSE | `TauFit-linux-x86_64.tar.gz` | Rozbal a spusť `./taufit/install.sh`. |

Aplikace se otevře ve vlastním okně (přes Edge ve Windows, Chrome/Chromium na Linuxu; jinak v běžné kartě prohlížeče). Při prvním spuštění vybereš složku pro data (může být na externím disku). Ukončení: zavři okno, nebo tlačítko **Ukončit** vlevo dole.

Windows může u instalátoru ukázat upozornění SmartScreen („neznámý vydavatel“), protože instalátor není podepsaný placeným certifikátem: *Další informace → Přesto spustit*.

## Podrobný návod

Viz [CTI_ME.md](CTI_ME.md): práce s projekty, Kepler (zadávání `KIC …`), délka segmentů, kontrola Nyquistovy frekvence, spuštění ze zdrojových kódů.

## Pro vývoj

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python taufit.py
```

Testy: `tests/check_preparation.py`, `tests/check_server.py`, `tests/check_kepler.py`, `node tests/check_frontend.cjs`.
Sestavení: `packaging/linux/build.sh` (AppImage), `packaging/windows/build.ps1 -Installer` (Windows). Po vytvoření značky `v1.2.3` vše sestaví a zveřejní GitHub Actions (`.github/workflows/release.yml`).
