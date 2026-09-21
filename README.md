# Generator faktur testowych KSeF FA(3)

Skrypt w Pythonie generujący dowolną liczbę faktur XML zgodnych **1:1 ze
schematem FA(3)** (namespace `http://crd.gov.pl/wzor/2025/06/25/13775/`),
gotowych do wrzucenia na SFTP, skąd konsumuje je system docelowy.

Schemat oraz konwencje (numer KSeF, CRC-8) pochodzą z oficjalnych źródeł
Ministerstwa Finansów / CIRF MF:

- XSD: [CIRFMF/ksef-docs – schemat_FA(3)_v1-0E.xsd](https://github.com/CIRFMF/ksef-docs/blob/main/faktury/schemy/FA/schemat_FA%283%29_v1-0E.xsd)
  (lokalna kopia w katalogu [schema/](schema/) wraz z importowanymi XSD,
  dzięki czemu walidacja działa w pełni offline),
- format numeru KSeF: [CIRFMF/ksef-docs – numer-ksef.md](https://github.com/CIRFMF/ksef-docs/blob/main/faktury/numer-ksef.md),
- struktura faktury wzorowana na oficjalnym przykładzie z
  [CIRFMF/ksef-client-csharp](https://github.com/CIRFMF/ksef-client-csharp/blob/main/KSeF.Client.Tests.Core/Templates/invoice-template-fa-3-with-custom-Subject3.xml).

> **Uwaga:** jeden plik XML = jedna faktura. Tak definiuje to schemat FA(3) —
> elementem głównym dokumentu jest pojedyncza `<Faktura>`. „Wiele faktur"
> uzyskuje się liczbą plików (`--ilosc`), nie wieloma fakturami w jednym pliku.

## Katalogi wyjściowe

Każde uruchomienie zapisuje faktury w **osobnym podkatalogu**
`<katalog>/RRRRMMDD_NNN` — data generacji plus kolejna iteracja tego dnia
(`001`, `002`, …, wyznaczana na podstawie istniejących podkatalogów), więc
kolejne partie nie mieszają się ze sobą:

```
faktury_wyjsciowe/
├── 20260813_001/   # pierwsze uruchomienie z 13.08.2026
├── 20260813_002/   # drugie uruchomienie tego dnia
└── 20260814_001/   # pierwsze uruchomienie następnego dnia
```

Stare zachowanie (pliki wprost w `--katalog`) przywraca opcja
`--bez-podfolderow`.

## Wymagania

- Python 3.9+ — sam generator korzysta **wyłącznie z biblioteki standardowej**,
- opcjonalnie `pip install lxml` — tylko do walidacji XSD (`--waliduj`,
  `--tylko-waliduj`) i testów.

## Szybki start

Tryb interaktywny (kreator zapyta m.in. o rolę Podmiot3 i NIP-y):

```bash
python3 generator_ksef.py
```

10 000 faktur z faktorem jako Podmiot3, z walidacją po generacji:

```bash
python3 generator_ksef.py --ilosc 10000 --rola-podmiot3 1 --nip-podmiot3 3333333333 --waliduj
```

Faktury rozdzielone rotacyjnie pomiędzy dłużników z pliku
(format pliku — patrz sekcja [Plik dłużników](#plik-dłużników-opcjonalny)):

```bash
python3 generator_ksef.py --ilosc 10000 --plik-dluznikow dluznicy.txt
```

## Jak numerowane są faktury

Prefiksem obu numeracji jest **data uruchomienia generatora** (RRRRMMDD),
a licznik rośnie **o 1** dla każdej kolejnej faktury:

| Co | Wzór | Przykład |
|----|------|----------|
| numer KSeF (= nazwa pliku) | `NIP-RRRRMMDD-HEX12-CRC` | `1111111111-20260805-734965000000-01` |
| numer faktury (pole P_2) | `FV/RRRRMMDD/n` | `FV/20260805/1`, `FV/20260805/2`, … |

Numer KSeF ma strukturę z oficjalnej dokumentacji: NIP sprzedawcy, data,
12 znaków szesnastkowych (inkrementowana część techniczna) oraz suma CRC-8
(wielomian `0x07`, wartość początkowa `0x00`, liczona z pierwszych 32 znaków).
Wygenerowane numery przechodzą wzorzec `TNumerKSeF` wprost ze schematu FA(3).

### Gwarancja unikalności numerów KSeF

Numery KSeF **nigdy się nie powtarzają między uruchomieniami**. Przed
generacją skrypt rezerwuje zakres liczników w pliku stanu (domyślnie
`stan_numeracji_ksef.json` obok skryptu, do zmiany opcją `--plik-stanu`),
osobno dla każdej pary (NIP sprzedawcy, data). Rezerwacja zostaje w pliku
nawet po przerwanym uruchomieniu, a jednoczesne uruchomienia są
serializowane blokadą pliku, więc licznik nigdy nie wraca do użytej
wartości. Po skasowaniu pliku stanu numeracja rusza od wartości pochodnej
czasu (kolizja możliwa tylko przy dwóch startach w tej samej sekundzie).
Jawny `--start-hex` jest honorowany jako tryb odtwarzalny, ale **omija tę
gwarancję** — przy wejściu w zarezerwowany zakres skrypt tylko ostrzega.

## Sekcja DodatkowyOpis

Każda faktura zawiera w sekcji `Fa` trzy pola `DodatkowyOpis`
(klucz–wartość), z których system docelowy odczytuje numer KSeF:

```xml
<DodatkowyOpis>
  <Klucz>KSeFReferenceNumber</Klucz>
  <Wartosc>1111111111-20260806-742B01000000-C4</Wartosc>
</DodatkowyOpis>
<DodatkowyOpis>
  <Klucz>InvoicingDate</Klucz>
  <Wartosc>06.08.2026 00:00:00</Wartosc>
</DodatkowyOpis>
<DodatkowyOpis>
  <Klucz>KSeFAcquisitionTimeStamp</Klucz>
  <Wartosc>06.08.2026 08:34:41</Wartosc>
</DodatkowyOpis>
```

- `KSeFReferenceNumber` — numer KSeF faktury, identyczny z nazwą pliku,
- `InvoicingDate` — data wystawienia (pole P_1) z godziną `00:00:00`,
- `KSeFAcquisitionTimeStamp` — moment przyjęcia w KSeF (czas generacji),
  format `DD.MM.RRRR GG:MM:SS`.

## Plik sprzedawców (opcjonalny)

Opcja `--plik-sprzedawcow` przyjmuje plik w **tym samym formacie co plik
dłużników** (`NIP` albo `NIP;Nazwa` na linię). Każda kolejna faktura dostaje
kolejny NIP z pliku (round-robin) jako sprzedawcę (`Podmiot1`). Numer KSeF
faktury zaczyna się od NIP-u jej sprzedawcy, więc liczniki numeracji KSeF są
rezerwowane w pliku stanu **osobno dla każdego NIP-u sprzedawcy** —
unikalność numerów między uruchomieniami jest zachowana. Bez pliku sprzedawcą
jest stały `--nip-sprzedawcy` / `--nazwa-sprzedawcy`.

Przy podanych **obu plikach** (sprzedawców i dłużników) pary
(sprzedawca, nabywca) pokrywają **iloczyn kartezjański** obu list: nabywca
zmienia się co fakturę, sprzedawca co pełny cykl nabywców, więc każda
kombinacja występuje równo często (np. 10 sprzedawców × 20 dłużników = 200
par; przy `--ilosc 5000` każda para dostanie dokładnie 25 faktur).

## Plik dłużników (opcjonalny)

Plik tekstowy, jeden wpis na linię: `NIP` albo `NIP;Nazwa`
(puste linie i linie od `#` są pomijane, separatory `-`/spacje w NIP dozwolone):

```
# środowisko TEST-1
5265877635
1111111111;Spółka Alfa Sp. z o.o.
222-222-22-22 ; Beta S.A.
```

Każda kolejna faktura dostaje **kolejny NIP z pliku (round-robin)** jako
nabywcę/dłużnika (`Podmiot2`), więc system docelowy dopasuje faktury do bytów
istniejących w danym środowisku. **Bez pliku** skrypt działa normalnie —
wszystkie faktury dostają stałego nabywcę z `--nip-nabywcy` / `--nazwa-nabywcy`.

NIP-y są sprawdzane wzorcem `etd:TNrNIP` ze schematu (niezgodne przerywają
generację — takie pliki i tak odrzuciłby KSeF); błędna suma kontrolna NIP
daje tylko ostrzeżenie. Jeżeli chcesz mimo błędnych wpisów dokończyć
generację, dodaj flagę `--ignoruj-bledne-nipy` — wpisy niezgodne z wzorcem
zostaną pominięte z ostrzeżeniem, a skrypt wygeneruje faktury z pozostałymi.

## Podmiot3 (faktor)

Domyślnie każda faktura zawiera sekcję `Podmiot3` z rolą **1 = Faktor**
i NIP-em z `--nip-podmiot3`. Kreator interaktywny pyta o rolę i NIP; z CLI:

```bash
python3 generator_ksef.py --rola-podmiot3 1 --nip-podmiot3 3333333333 --nazwa-podmiot3 "Mój Faktor S.A."
```

Role wg schematu FA(3): 1 Faktor, 2 Odbiorca, 3 Podmiot pierwotny,
4 Dodatkowy nabywca, 5 Wystawca faktury, 6 Dokonujący płatności, 7/8 JST
wystawca/odbiorca, 9/10 członek grupy VAT wystawca/odbiorca, 11 Pracownik.
Sekcję można wyłączyć: `--bez-podmiot3`.

Przy roli 1 (faktor) sekcja `Platnosc` zawiera `RachunekBankowyFaktora`
z NRB o poprawnych cyfrach kontrolnych (mod 97).

## Waluta obca

Domyślną walutą faktury jest PLN. Fakturę w walucie obcej generują opcje
`--waluta` (kod ISO 4217) i `--kurs-waluty` (kurs do przeliczenia podatku
VAT na PLN, wymagany dla waluty obcej, maks. 6 miejsc po przecinku):

```bash
python3 generator_ksef.py --ilosc 100 --waluta EUR --kurs-waluty 4.3215
```

Zgodnie ze schematem FA(3) faktura walutowa zawiera wtedy dodatkowo:

- `Fa/KodWaluty` — kod waluty (np. `EUR`),
- `FaWiersz/KursWaluty` — kurs stosowany do wyliczenia kwoty podatku
  (dział VI ustawy o VAT) na każdej pozycji,
- `Fa/P_14_1W` / `P_14_2W` / `P_14_3W` — **naliczenie podatku VAT w PLN**:
  kwota podatku z pola `P_14_x` przeliczona na złote podanym kursem
  (art. 106e ust. 11 ustawy), dla stawki 23/8/5 odpowiednio.

Kwoty `P_13_x`, `P_14_x` i `P_15` pozostają w walucie faktury.

## Faktury korygujące

Opcja `--korekty KATALOG` generuje **faktury korygujące** (`RodzajFaktury=KOR`)
do faktur pierwotnych wczytanych z `KATALOGU` — czyli z wcześniejszych
uruchomień tego generatora (katalog przeszukiwany jest rekurencyjnie, więc
można wskazać zarówno katalog zbiorczy `faktury_wyjsciowe`, jak i pojedynczy
podkatalog `RRRRMMDD_NNN`):

```bash
# 1. generujemy faktury pierwotne
python3 generator_ksef.py --ilosc 100 --katalog faktury_wyjsciowe

# 2. generujemy korekty odnoszące się do nich
python3 generator_ksef.py --ilosc 20 --korekty faktury_wyjsciowe --waliduj
```

Każda korekta odnosi się do kolejnej faktury pierwotnej (round-robin) i:

- wypełnia `DaneFaKorygowanej`: `DataWystFaKorygowanej` (P_1 pierwotnej),
  `NrFaKorygowanej` (P_2 pierwotnej) oraz `NrKSeF=1` z
  `NrKSeFFaKorygowanej` — numerem KSeF faktury pierwotnej (nazwa jej pliku),
- **przejmuje sprzedawcę i nabywcę z faktury pierwotnej** (Podmiot1/Podmiot2),
  dzięki czemu numer KSeF korekty zaczyna się od NIP-u sprzedawcy faktury
  korygowanej (liczniki rezerwowane per NIP, jak przy `--plik-sprzedawcow`),
- ma **ujemne kwoty** (korekta in minus): `P_13_x`, `P_14_x`, `P_15` i pozycje,
- nie zawiera sekcji `Platnosc`,
- numerowana jest domyślnie prefiksem `FVK/RRRRMMDD/n` (do zmiany opcją
  `--prefiks-numeru`), a własne numery KSeF korekt rezerwowane są w pliku
  stanu jak zwykle — nie kolidują z numerami faktur pierwotnych ani
  późniejszych partii.

Opcje dodatkowe: `--przyczyna-korekty` (domyślnie „Korekta testowa") oraz
`--typ-korekty {1,2,3}` (skutek korekty: 1 = w dacie ujęcia faktury
pierwotnej, 2 = w dacie wystawienia korekty — domyślnie, 3 = w dacie innej).
Trybu `--korekty` nie łączy się z `--plik-sprzedawcow`/`--plik-dluznikow` —
dane podmiotów pochodzą z faktur pierwotnych. Pliki z katalogu, które nie są
czytelnymi fakturami FA(3) z kompletem danych, są pomijane z ostrzeżeniem.

## Najważniejsze opcje

| Opcja | Znaczenie (domyślnie) |
|-------|------------------------|
| `--ilosc N` | liczba faktur (10) |
| `--katalog DIR` | katalog wyjściowy (`faktury_wyjsciowe`) |
| `--bez-podfolderow` | pliki wprost w `--katalog` zamiast podkatalogu `RRRRMMDD_NNN` |
| `--nip-sprzedawcy` / `--nazwa-sprzedawcy` | Podmiot1 (`1111111111`) |
| `--plik-sprzedawcow PLIK` | NIP-y sprzedawców przydzielane rotacyjnie jako Podmiot1 (numer KSeF per NIP) |
| `--nip-nabywcy` / `--nazwa-nabywcy` | Podmiot2, gdy brak pliku dłużników (`2222222222`) |
| `--plik-dluznikow PLIK` | NIP-y dłużników przydzielane rotacyjnie jako Podmiot2 |
| `--ignoruj-bledne-nipy` | pomijaj NIP-y niezgodne z wzorcem w plikach (zamiast przerywać generację) |
| `--rola-podmiot3 N` / `--nip-podmiot3` / `--bez-podmiot3` | Podmiot3 (rola 1 = Faktor) |
| `--prefiks-numeru` | prefiks P_2 (`FV/RRRRMMDD/`) |
| `--start-numer N` / `--start-hex HEX` | początki obu liczników (1 / rezerwacja z pliku stanu) |
| `--plik-stanu PLIK` | plik stanu numeracji KSeF (`stan_numeracji_ksef.json` obok skryptu) |
| `--data-wystawienia RRRR-MM-DD` | pole P_1 (dziś) |
| `--netto KWOTA` / `--stawka-vat {5,8,23}` / `--linie N` | kwoty i pozycje (100.00 / 23 / 1) |
| `--waluta ISO` / `--kurs-waluty KURS` | faktura w walucie obcej (PLN / wymagany dla waluty obcej) |
| `--korekty KATALOG` | faktury korygujące (KOR) do faktur pierwotnych z KATALOGU |
| `--przyczyna-korekty` / `--typ-korekty {1,2,3}` | pola korekty („Korekta testowa" / 2) |
| `--rozne-kwoty` | deterministycznie różnicuje kwoty między fakturami |
| `--termin-platnosci-dni N` / `--bez-platnosci` | sekcja Platnosc (30 dni) |
| `--waliduj [N]` | po generacji walidacja XSD wszystkich plików albo próbki N |
| `--tylko-waliduj` | tylko walidacja istniejących plików w `--katalog` |
| `--cicho` | bez komunikatów o postępie |

Pełna lista: `python3 generator_ksef.py --help`.

## Wydajność i poprawność

- ok. **8 000+ faktur/s** (10 000 plików w ~1,2 s na macOS/APFS) — szablon XML
  budowany raz, per faktura tylko podstawienia wartości,
- kwoty liczone na `Decimal` (nigdy float): `P_13_x + P_14_x = P_15` zawsze
  się zgadza, VAT zaokrąglany kupiecko (ROUND_HALF_UP),
- wartości tekstowe (nazwy, numery) są escapowane XML-owo,
- **walidacja offline**: `--waliduj` sprawdza pliki lokalną kopią oficjalnego
  XSD (importy schematów rozwiązywane do plików w `schema/`, zero sieci),
- 10 000 wygenerowanych plików przechodzi walidację w ~1,6 s.

## Testy

```bash
python3 test_generator.py          # albo: python3 -m pytest test_generator.py -v
```

Testy pokrywają m.in.: wektor kontrolny CRC-8, zgodność numeru KSeF ze wzorcem
`TNumerKSeF` ze schematu, inkrementację obu numeracji, wzorzec i sumę kontrolną
NIP, cyfry kontrolne NRB, wczytywanie pliku dłużników (BOM, komentarze,
separatory), round-robin dłużników, działanie **bez** pliku dłużników, sumy
kwot na `Decimal`, escaping XML, walidację XSD wszystkich wariantów
konfiguracji, trzy pola `DodatkowyOpis` (w tym zgodność `KSeFReferenceNumber`
z nazwą pliku), unikalność numerów KSeF między uruchomieniami
(rezerwacje w pliku stanu, odporność na uszkodzony plik stanu, czyszczenie
wpisów ze starych dat) oraz faktury korygujące (wiązanie z fakturą pierwotną
przez `DaneFaKorygowanej`, przejęcie podmiotów, ujemne kwoty, walidacja XSD).

## Struktura wygenerowanej faktury

`Naglowek` (FA (3) / wariant 3) → `Podmiot1` (sprzedawca) → `Podmiot2`
(nabywca/dłużnik, `JST=2`, `GV=2`) → `Podmiot3` (np. faktor, `Rola=1`) →
`Fa` (`KodWaluty`, `P_1`, `P_2`, sumy `P_13_x`/`P_14_x`/`P_15`, dla waluty
obcej dodatkowo `P_14_xW` z podatkiem w PLN, `Adnotacje` z flagami
negatywnymi, `RodzajFaktury=VAT`, trzy pola `DodatkowyOpis` z numerem KSeF
i znacznikami czasu, pozycje `FaWiersz` — dla waluty obcej z `KursWaluty`,
`Platnosc` z terminem, przelewem i rachunkiem) — kolejność elementów 1:1
ze schematem.
