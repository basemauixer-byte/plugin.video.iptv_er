# | IPTV.ER | — SOUTH-FORK · 1.0.1

Samostatný video addon pro Kodi s datovým katalogem IPTV-ORG. Cílen na Kodi 22
PIERS a Arctic Fuse 3, bez úprav souborů skinu nebo ostatních addonů.
Python 3, pouze standardní knihovna a Kodi API. Není potřeba Docker, MariaDB,
externí daemon ani API klíč.

## Změny 1.0.1

- Samostatná neutrální kategorie 18+ v hlavním menu. Kanály označené IPTV-ORG
  jako NSFW jsou nadále ve standardních seznamech skryté, pokud je nezapneš
  v nastavení. Počet stanic závisí na aktuálních datech IPTV-ORG.
- Všechny položky katalogu předávají Kodi/Yatse lokální grafiku. Pokud ještě
  není ověřené logo v cache, zobrazí se automaticky vygenerovaná PNG karta
  s názvem stanice (nebo univerzální ikona). Žádný prázdný vzdálený odkaz.
  Na pozadí se postupně stahují loga právě procházených stanic. Podporovány
  jsou PNG, JPEG a WebP; SVG či chybné odpovědi nahrazuje karta. Pro CZ
  zkouší alternativní obrázek z XMLTV. Po stažení obnov seznam v Kodi/Yatse,
  případně znovu načti jeho lokální cache obrázků.
- Automatický CZ EPG ze dvou veřejných zdrojů, primárně EPGShare01,
  sekundárně FreeEPG. Import po vytvoření katalogu a následně každých
  šest hodin; ručně SPRÁVA KATALOGU → AKTUALIZOVAT TV PROGRAM.
  Párování normalizovaných ID, názvů a ověřených aliasů. Při nejednoznačnosti
  se program raději nepřiřadí. Vlastní XMLTV URL je i nadále volitelná a její
  přesně spárované programy mají přednost.
- CZ EPG se též ukládá do `cz-guide.xml` v profilu addonu pro PVR.
  Po aktualizaci EPG znovu exportuj M3U; jeho česká ID odpovídají XMLTV.
  V IPTV Simple Client nastav tento soubor jako místní XMLTV zdroj.
- Aktualizace stejného addon ID zachová existující SQLite, oblíbené a historii.

## Instalace

1. V Kodi: Nastavení → Systém → Doplňky → Neznámé zdroje (je-li třeba).
2. Doplňky → Instalovat ze souboru ZIP → vyber instalační ZIP.
3. Video doplňky → | IPTV.ER |. První spuštění stáhne API IPTV-ORG
   (přibližně 26 MB dat k 20. 12. 2026).
4. Při prvním načtení vyčkej; při výpadku Internetu lze synchronizaci zopakovat
   ve SPRÁVA KATALOGU. Další spuštění využívají lokální SQLite databázi.

## Funkce

- Katalog stanic seskupených podle ID a dostupných přiřazených HTTP(S) streamů.
  Streamy bez přiřazeného ID se záměrně neimportují (nelze spolehlivě spojit metadata).
- Řazení podle země, kategorie, jazyka, kvality a kombinované filtry, stránkování.
- Vyhledávání i bez diakritiky, včetně alternativních názvů.
- Oblíbené a historie požadavků na přehrávání; historie neznamená potvrzenou
  úspěšnost dekódování streamu.
- Kontextové menu stanice: výběr alternativy, kontrola HTTP dostupnosti, EPG
  a detaily. Upřednostňuje čerstvě ověřené dostupné zdroje a následně rozlišení.
- Volitelná kontrola až tří zdrojů před přehráním. Jde o předběžnou HTTP
  kontrolu, ne ověření všech HLS segmentů nebo automatický restart přehrávače
  po výpadku. Některé platné streamy mohou kontrolou neprojít.
- Volitelná kontrola na pozadí (5 zdrojů za 30 minut mimo přehrávání).
- Automatický refresh katalogu po 24 hodinách, pokud byl katalog již vytvořen.
  Neúspěšný import nepřepíše předchozí platná data, nedotýká se oblíbených.
- Vlastní logo, tmavé kontrastní karty kategorií, loga stanic z IPTV-ORG.
  Fanart je ve výchozím stavu vypnutý a lze jej zapnout v nastavení.
- Videa se přehrávají prostřednictvím Kodi VideoPlayer. Volitelný InputStream
  Adaptive používej jen pokud je nainstalovaný a stream jej potřebuje.
- Export M3U oblíbených i předvolených výběrů. Nic nepřepisuje v PVR nastavení.
- Kanály označené zdrojem jako NSFW jsou ve výchozím stavu skryté.

## Arctic Fuse 3

V konfiguraci widgetu vyber Video doplňky → | IPTV.ER | → příslušný seznam,
nebo použij vlastní cestu pluginu. Skin vybírá konkrétní typ zobrazení;
doporučen je seznam/landscape (loga stanic jsou různých poměrů stran).
Addon předává Kodi artwork, název, popis, žánry, kvalitu a kontextové menu,
neinstaluje vlastní skin override.

Widgetové cesty:
```text
plugin://plugin.video.iptv_er/?action=list&widget=1&mode=fav&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&mode=recent&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&country=CZ&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&country=SK&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&category=movies&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&category=documentary&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&category=music&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&category=sports&limit=20
plugin://plugin.video.iptv_er/?action=list&widget=1&language=ces&min_height=720&limit=20
```
Widgety nevyvolávají první synchronizaci. Otevři nejprve addon.
Parametry lze kombinovat. `limit` je omezen na 1–100, v běžném seznamu
je počet položek nastavitelný. Při vypnutém fanartu si pozadí zvolí skin.

## TV program (EPG)

Český EPG je od 1.0.1 zapnutý automaticky. Pro další vlastní EPG:
Nastavení addonu → TV program → URL XMLTV. Musí jít o dostupný XMLTV
soubor (.xml či .xml.gz). Poté SPRÁVA KATALOGU → AKTUALIZOVAT TV PROGRAM.
Addon spáruje ID stanice, například `CT1.cz`, nebo feed ID `stanice@feed`
podle skutečných identifikátorů v API. XMLTV s odlišnými identifikátory je
nutno nejprve namapovat externě; data XMLTV se stahují automaticky a nejsou součástí tohoto ZIPu.
Bez kompatibilního XMLTV zůstane EPG prázdné, katalog funguje dál.

## PVR IPTV Simple Client

V SPRÁVA KATALOGU zvol EXPORT OBLÍBENÝCH nebo EXPORT FILTROVANÉHO KATALOGU.
Výsledný soubor `favourites.m3u` nebo `catalogue.m3u` nastav jako místní
M3U playlist v PVR IPTV Simple Client. XMLTV URL v PVR nastav samostatně.
Export je okamžitý snímek a lze jej kdykoliv obnovit. Kodi-specifické HTTP
hlavičky jsou předávány ve formátu URL|headers; jiné přehrávače mohou
vyžadovat jiné kódování. Streamy se přehrávají přímo, bez proxy.

## Data a diagnostika — Linux Flatpak Kodi

```text
~/.var/app/tv.kodi.Kodi/data/userdata/addon_data/plugin.video.iptv_er/
  catalogue.sqlite3
  favourites.m3u       (po exportu)
  catalogue.m3u        (po exportu)
  cz-guide.xml         (po CZ EPG synchronizaci)
  artwork/             (lokální loga a náhradní grafika)
  settings.xml         (spravuje Kodi)
```
Klasická instalace: `~/.kodi/userdata/addon_data/plugin.video.iptv_er/`.

Log Flatpak Kodi: `~/.var/app/tv.kodi.Kodi/data/temp/kodi.log`.
```sh
grep -F '[IPTV.ER]' ~/.var/app/tv.kodi.Kodi/data/temp/kodi.log
```
Před ručním kopírováním SQLite databáze ukonči Kodi (WAL soubor).
Seznamy se získávají z veřejného IPTV-ORG API; addon neposkytuje vlastní
vysílání, nepřekonává geo-blokace, DRM, přihlášení ani jiná omezení.
Používej streamy, ke kterým máš oprávnění. Dostupnost externích streamů
a log se může časem změnit.

## Ověření vydání

- Syntaxe Pythonu, XML manifest a konfigurace.
- Skutečný import všech 7 JSON datasetů IPTV-ORG (20. 12. 2026):
  10 518 identifikovaných kanálů, 16 664 záznamů streamů.
- 12 automatických testů: filtry, stránkování, normalizace, zachování dat
  při obnově, oblíbené, historie, výběr streamu, M3U, XMLTV a simulované Kodi
  trasy včetně přehrání a widgetů, český EPG, náhradní artwork a 18+ kategorii.
- Test živých XMLTV dat: 76 z 85 českých stanic, 9 035 pořadů; jde o snímek, nikoli garantované pokrytí všech stanic.
- Testy neproběhly v běžícím Kodi 22/AF3. Skutečné přehrání a vykreslení
  konkrétním skinem zůstává k ověření na cílovém zařízení.

Datový zdroj: https://github.com/iptv-org/api
Playlisty: https://github.com/iptv-org/iptv
