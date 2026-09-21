#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Generator faktur testowych KSeF FA(3).

Generuje dowolną liczbę plików XML faktur zgodnych 1:1 ze schematem
FA(3) (namespace http://crd.gov.pl/wzor/2025/06/25/13775/), gotowych
do wrzucenia na SFTP w celu konsumpcji przez system docelowy.

- jeden plik XML = jedna faktura (tak definiuje to schemat FA(3):
  element główny to pojedyncza <Faktura>),
- każde uruchomienie zapisuje faktury w osobnym podkatalogu
  <katalog>/RRRRMMDD_NNN (data generacji + kolejna iteracja tego dnia;
  do wyłączenia opcją --bez-podfolderow),
- numer KSeF oraz numer faktury inkrementowane o 1 dla każdej kolejnej
  faktury; prefiksem obu jest data generacji (RRRRMMDD),
- unikalność numerów KSeF między uruchomieniami gwarantuje plik stanu
  (domyślnie stan_numeracji_ksef.json obok skryptu): każde uruchomienie
  najpierw rezerwuje w nim zakres liczników, więc kolejne uruchomienia
  nigdy nie powtórzą wcześniej użytego numeru KSeF,
- każda faktura dostaje w sekcji Fa trzy pola DodatkowyOpis:
  KSeFReferenceNumber (numer KSeF faktury), InvoicingDate (data
  wystawienia) i KSeFAcquisitionTimeStamp (moment przyjęcia w KSeF),
- Podmiot3 w wybranej roli (domyślnie 1 = Faktor) z podanym NIP,
- opcjonalnie plik z NIP-ami sprzedawców: każda faktura dostaje jako
  sprzedawcę (Podmiot1) kolejny NIP z pliku (round-robin), a numer KSeF
  faktury zaczyna się od NIP-u jej sprzedawcy (liczniki numerów KSeF
  rezerwowane osobno dla każdego NIP-u); gdy podany jest też plik
  dłużników, pary (sprzedawca, nabywca) pokrywają iloczyn kartezjański
  obu list - każda kombinacja występuje równo często,
- opcjonalnie plik z NIP-ami dłużników: każda faktura dostaje jako
  nabywcę (Podmiot2) kolejny NIP z pliku (round-robin), dzięki czemu
  system docelowy dopasuje faktury do istniejących w środowisku bytów,
- NIP-y z plików sprzedawców/dłużników są sprawdzane wzorcem schematu;
  niezgodne wpisy przerywają generację, chyba że podano --ignoruj-bledne-nipy
  (wtedy są pomijane z ostrzeżeniem),
- faktury w walucie obcej (opcja --waluta): KodWaluty z kodem ISO 4217,
  KursWaluty na pozycjach oraz kwoty podatku przeliczone na PLN w polach
  P_14_xW (naliczenie podatku VAT w PLN, art. 106e ust. 11 ustawy),
- faktury korygujące (opcja --korekty KATALOG): RodzajFaktury=KOR, sekcja
  DaneFaKorygowanej odnosząca się do faktur pierwotnych wczytanych z
  KATALOGU (wcześniejsze uruchomienia generatora) - każda korekta wskazuje
  numer faktury korygowanej (P_2), jej datę wystawienia i numer KSeF,
  przejmując od niej też sprzedawcę i nabywcę; kwoty korekty są ujemne,
- walidacja wygenerowanych plików lokalnym schematem XSD (opcja --waliduj).

Uruchomienie bez argumentów w terminalu włącza tryb interaktywny (kreator).

Wymagania: Python 3.9+ (sam generator: wyłącznie biblioteka standardowa;
walidacja XSD: dodatkowo pakiet lxml).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from xml.sax.saxutils import escape

# ---------------------------------------------------------------------------
# Stałe schematu FA(3)
# ---------------------------------------------------------------------------

NAMESPACE_FA3 = "http://crd.gov.pl/wzor/2025/06/25/13775/"
KATALOG_SCHEMATU = Path(__file__).resolve().parent / "schema"
PLIK_XSD = KATALOG_SCHEMATU / "schemat_FA3_v1-0E.xsd"

ROLE_PODMIOT3 = {
    1: "Faktor",
    2: "Odbiorca",
    3: "Podmiot pierwotny",
    4: "Dodatkowy nabywca",
    5: "Wystawca faktury",
    6: "Dokonujący płatności",
    7: "Jednostka samorządu terytorialnego - wystawca",
    8: "Jednostka samorządu terytorialnego - odbiorca",
    9: "Członek grupy VAT - wystawca",
    10: "Członek grupy VAT - odbiorca",
    11: "Pracownik",
}

# stawka VAT -> (element sumy netto, element sumy VAT) w sekcji Fa
STAWKI_VAT = {
    "23": ("P_13_1", "P_14_1"),
    "8": ("P_13_2", "P_14_2"),
    "5": ("P_13_3", "P_14_3"),
}

# TypKorekty -> opis (tns:TTypKorekty ze schematu FA(3))
TYPY_KOREKTY = {
    1: "Korekta skutkująca w dacie ujęcia faktury pierwotnej",
    2: "Korekta skutkująca w dacie wystawienia faktury korygującej",
    3: "Korekta skutkująca w dacie innej",
}

# wzorzec NIP z etd:TNrNIP (ElementarneTypyDanych_v10-0E.xsd)
_WZORZEC_NIP = re.compile(r"[1-9]((\d[1-9])|([1-9]\d))\d{7}\Z")

# ---------------------------------------------------------------------------
# Numer KSeF: NIP(10)-RRRRMMDD-XXXXXXXXXXXX-CC
# CRC-8 (wielomian 0x07, wartość początkowa 0x00) z pierwszych 32 znaków.
# Format zgodny z tns:TNumerKSeF oraz dokumentacją CIRFMF (numer-ksef.md).
# ---------------------------------------------------------------------------


def _tabela_crc8() -> list[int]:
    tabela = []
    for bajt in range(256):
        crc = bajt
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
        tabela.append(crc)
    return tabela


_CRC8 = _tabela_crc8()


def crc8(dane: bytes) -> int:
    crc = 0x00
    for bajt in dane:
        crc = _CRC8[crc ^ bajt]
    return crc


def numer_ksef(nip: str, data_rrrrmmdd: str, licznik: int) -> str:
    """Buduje numer KSeF; licznik to 48-bitowa część techniczna."""
    if not (0 <= licznik <= 0xFFFFFFFFFFFF):
        raise ValueError("licznik części technicznej numeru KSeF poza zakresem 48 bitów")
    baza = f"{nip}-{data_rrrrmmdd}-{licznik:012X}"  # 32 znaki
    return f"{baza}-{crc8(baza.encode('ascii')):02X}"


# ---------------------------------------------------------------------------
# Plik stanu numeracji: gwarancja niepowtarzalnych numerów KSeF między
# uruchomieniami. Przed generacją rezerwowany jest zakres liczników części
# technicznej dla pary (NIP sprzedawcy, data) - rezerwacja zostaje w pliku
# nawet po przerwanym uruchomieniu, więc licznik nigdy nie cofa się do
# wartości już użytej.
# ---------------------------------------------------------------------------

PLIK_STANU_DOMYSLNY = Path(__file__).resolve().parent / "stan_numeracji_ksef.json"

_MAKS_LICZNIK = 0xFFFFFFFFFFFF  # 48 bitów


def _licznik_z_czasu() -> int:
    """Wartość startowa pochodna czasu - zabezpieczenie na wypadek utraty pliku
    stanu (kolizja możliwa tylko przy dwóch startach w tej samej sekundzie)."""
    return (int(time.time()) & 0xFFFFFF) << 24


@contextmanager
def _blokada_pliku(sciezka: Path):
    """Wyłączna blokada międzyprocesowa (fcntl); na platformach bez fcntl
    rezerwacja działa bez blokady (jednoczesne uruchomienia na własne ryzyko)."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    with open(sciezka, "w") as uchwyt:
        fcntl.flock(uchwyt, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(uchwyt, fcntl.LOCK_UN)


def _wczytaj_stan(plik: Path) -> dict[str, int]:
    if not plik.exists():
        return {}
    try:
        dane = json.loads(plik.read_text(encoding="utf-8"))
        if not isinstance(dane, dict):
            raise ValueError("oczekiwano obiektu JSON")
    except (ValueError, OSError) as exc:
        print(f"UWAGA: nie można odczytać pliku stanu {plik} ({exc}) - "
              "numeracja ruszy od wartości pochodnej czasu.", file=sys.stderr)
        return {}
    return {klucz: wartosc for klucz, wartosc in dane.items()
            if isinstance(klucz, str) and isinstance(wartosc, int)
            and 0 <= wartosc <= _MAKS_LICZNIK + 1}


def _zapisz_stan(plik: Path, stan: dict[str, int]) -> None:
    tymczasowy = plik.with_name(plik.name + ".tmp")
    tymczasowy.write_text(json.dumps(stan, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tymczasowy, plik)


def zarezerwuj_zakres_ksef(plik_stanu: Path, nip: str, data_rrrrmmdd: str,
                           ilosc: int, start_zadany: int | None) -> int:
    """Rezerwuje w pliku stanu `ilosc` kolejnych liczników numeru KSeF i zwraca
    pierwszy z nich.

    Bez jawnego startu licznik to max(wartość z pliku stanu, pochodna czasu),
    więc numery nie powtórzą się między uruchomieniami ani po skasowaniu pliku
    stanu. Jawny `start_zadany` (--start-hex) jest honorowany jako tryb
    odtwarzalny, ale omija gwarancję unikalności - wtedy tylko ostrzegamy.
    """
    plik_stanu.parent.mkdir(parents=True, exist_ok=True)
    klucz = f"{nip}-{data_rrrrmmdd}"
    with _blokada_pliku(plik_stanu.with_name(plik_stanu.name + ".lock")):
        stan = _wczytaj_stan(plik_stanu)
        zajete_do = stan.get(klucz, 0)
        if start_zadany is None:
            start = max(zajete_do, _licznik_z_czasu())
        else:
            start = start_zadany
            if start < zajete_do:
                print(f"UWAGA: --start-hex {start:X} wchodzi w zakres liczników już "
                      f"zarezerwowanych dla {klucz} (do {zajete_do - 1:X}) - "
                      "numery KSeF mogą się powtórzyć.", file=sys.stderr)
        if start + ilosc - 1 > _MAKS_LICZNIK:
            raise SystemExit("Licznik numeru KSeF przekroczyłby 48 bitów - podaj mniejszy --start-hex.")
        stan[klucz] = max(zajete_do, start + ilosc)
        # numer KSeF zawsze nosi datę generacji, więc wpisy ze starszych dat
        # nigdy już nie będą potrzebne
        stan = {k: v for k, v in stan.items() if k.rsplit("-", 1)[-1] >= data_rrrrmmdd}
        _zapisz_stan(plik_stanu, stan)
    return start


# ---------------------------------------------------------------------------
# Katalog wyjściowy: osobny podkatalog dla każdego uruchomienia
# ---------------------------------------------------------------------------


def katalog_uruchomienia(baza: Path, data_rrrrmmdd: str) -> Path:
    """Podkatalog bieżącego uruchomienia: <baza>/RRRRMMDD_NNN, gdzie NNN to
    kolejna iteracja generacji danego dnia (na podstawie istniejących
    podkatalogów)."""
    wzorzec = re.compile(rf"{data_rrrrmmdd}_(\d{{3}})\Z")
    najwyzszy = 0
    if baza.exists():
        for wpis in baza.iterdir():
            if wpis.is_dir():
                trafienie = wzorzec.fullmatch(wpis.name)
                if trafienie:
                    najwyzszy = max(najwyzszy, int(trafienie.group(1)))
    return baza / f"{data_rrrrmmdd}_{najwyzszy + 1:03d}"


# ---------------------------------------------------------------------------
# NIP
# ---------------------------------------------------------------------------

_WAGI_NIP = (6, 5, 7, 2, 3, 4, 5, 6, 7)


def nip_format_poprawny(nip: str) -> bool:
    """Zgodność z wzorcem etd:TNrNIP ze schematu (to odrzuci KSeF, nie suma kontrolna)."""
    return bool(_WZORZEC_NIP.match(nip))


def nip_suma_kontrolna_poprawna(nip: str) -> bool:
    if len(nip) != 10 or not nip.isdigit():
        return False
    return sum(int(c) * w for c, w in zip(nip[:9], _WAGI_NIP)) % 11 == int(nip[9])


def losowy_poprawny_nip(rng: random.Random) -> str:
    """Losuje NIP zgodny z wzorcem XSD i z poprawną sumą kontrolną."""
    while True:
        dziewiec = [rng.randint(1, 9)] + [rng.randint(0, 9) for _ in range(8)]
        if dziewiec[1] == 0 and dziewiec[2] == 0:
            continue  # wzorzec XSD nie dopuszcza dwóch zer na pozycjach 2-3
        suma = sum(c * w for c, w in zip(dziewiec, _WAGI_NIP)) % 11
        if suma != 10:
            return "".join(map(str, dziewiec)) + str(suma)


# ---------------------------------------------------------------------------
# NRB (numer rachunku bankowego) z poprawnymi cyframi kontrolnymi mod-97
# ---------------------------------------------------------------------------


def nrb_z_cyframi_kontrolnymi(bban24: str) -> str:
    """BBAN = 8 cyfr rozliczeniowych banku + 16 cyfr rachunku -> pełny 26-cyfrowy NRB."""
    if len(bban24) != 24 or not bban24.isdigit():
        raise ValueError("BBAN musi mieć dokładnie 24 cyfry")
    # 'PL' -> 2521; kontrola jak dla IBAN
    kontrola = 98 - int(bban24 + "252100") % 97
    return f"{kontrola:02d}{bban24}"


# ---------------------------------------------------------------------------
# Plik dłużników
# ---------------------------------------------------------------------------


@dataclass
class Dluznik:
    nip: str
    nazwa: str


def wczytaj_dluznikow(sciezka: Path, etykieta: str = "dłużników",
                      nazwa_domyslna: str = "Dłużnik",
                      ignoruj_bledne: bool = False) -> list[Dluznik]:
    """Format: jeden wpis na linię: NIP albo NIP;Nazwa. Puste linie i # pomijane.

    Ta sama funkcja wczytuje plik sprzedawców (--plik-sprzedawcow) - format
    jest identyczny, różnią się tylko etykiety w komunikatach.

    Z `ignoruj_bledne=True` (--ignoruj-bledne-nipy) wpisy niezgodne z wzorcem
    NIP schematu są pomijane z ostrzeżeniem zamiast przerywać generację.
    """
    dluznicy: list[Dluznik] = []
    bledne: list[str] = []
    for nr, linia in enumerate(sciezka.read_text(encoding="utf-8-sig").splitlines(), 1):
        linia = linia.strip()
        if not linia or linia.startswith("#"):
            continue
        czesci = [c.strip() for c in linia.split(";", 1)]
        nip = czesci[0].replace("-", "").replace(" ", "")
        nazwa = czesci[1] if len(czesci) > 1 and czesci[1] else f"{nazwa_domyslna} NIP {nip}"
        if not nip_format_poprawny(nip):
            komunikat = f"linia {nr}: '{czesci[0]}' - niezgodny z wzorcem NIP schematu FA(3)"
            if ignoruj_bledne:
                print(f"UWAGA: pomijam błędny wpis w pliku {etykieta}: {komunikat}.",
                      file=sys.stderr)
                continue
            bledne.append(f"  {komunikat}")
            continue
        if not nip_suma_kontrolna_poprawna(nip):
            print(f"UWAGA: NIP {nip} (linia {nr}) ma błędną sumę kontrolną - używam mimo to.",
                  file=sys.stderr)
        dluznicy.append(Dluznik(nip=nip, nazwa=nazwa))
    if bledne:
        raise SystemExit(f"Błędne wpisy w pliku {etykieta}:\n" + "\n".join(bledne))
    if not dluznicy:
        raise SystemExit(f"Plik {sciezka} nie zawiera żadnego poprawnego NIP.")
    return dluznicy


# ---------------------------------------------------------------------------
# Faktury korygujące: wczytanie faktur pierwotnych z wcześniejszych generacji
# ---------------------------------------------------------------------------

# uproszczony wzorzec numeru KSeF w nazwie pliku (pełny tns:TNumerKSeF
# jest sprawdzany w testach)
_WZORZEC_NAZWY_KSEF = re.compile(r"[0-9A-Z]{10}-\d{8}-[0-9A-F]{12}-[0-9A-F]{2}\Z")


@dataclass
class FakturaPierwotna:
    """Dane faktury wcześniej wygenerowanej, do której wystawiana jest korekta."""
    nr_ksef: str
    nr_faktury: str        # P_2
    data_wystawienia: str  # P_1
    nip_sprzedawcy: str
    nazwa_sprzedawcy: str
    nip_nabywcy: str
    nazwa_nabywcy: str


def wczytaj_faktury_pierwotne(katalog: Path) -> list[FakturaPierwotna]:
    """Wczytuje faktury pierwotne z katalogu (rekurencyjnie) - pliki *.xml
    wygenerowane tym skryptem. Numerem KSeF faktury pierwotnej jest nazwa
    pliku (tak zapisywane są faktury); gdy nazwa nie pasuje do wzorca numeru
    KSeF, numer odczytywany jest z pola DodatkowyOpis KSeFReferenceNumber.
    Pliki bez odczytywalnych danych są pomijane z ostrzeżeniem."""
    ns = {"fa": NAMESPACE_FA3}
    faktury: list[FakturaPierwotna] = []
    for plik in sorted(katalog.rglob("*.xml")):
        try:
            korzen = ET.parse(plik).getroot()
        except ET.ParseError:
            print(f"UWAGA: pomijam {plik} - nieczytelny XML.", file=sys.stderr)
            continue
        if korzen.tag != f"{{{NAMESPACE_FA3}}}Faktura":
            continue  # obcy XML w katalogu - pomijamy po cichu

        def _tekst(sciezka: str) -> str:
            return (korzen.findtext(sciezka, "", ns) or "").strip()

        nr_ksef = plik.stem if _WZORZEC_NAZWY_KSEF.match(plik.stem) else ""
        if not nr_ksef:
            for opis in korzen.findall("fa:Fa/fa:DodatkowyOpis", ns):
                if (opis.findtext("fa:Klucz", "", ns) or "") == "KSeFReferenceNumber":
                    nr_ksef = (opis.findtext("fa:Wartosc", "", ns) or "").strip()
                    break
        p1 = _tekst("fa:Fa/fa:P_1")
        p2 = _tekst("fa:Fa/fa:P_2")
        nip_sprz = _tekst("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP")
        nazwa_sprz = _tekst("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:Nazwa")
        nip_nab = _tekst("fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP")
        nazwa_nab = _tekst("fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:Nazwa")
        braki = [nazwa for nazwa, wartosc in (
            ("numer KSeF", nr_ksef), ("P_1", p1), ("P_2", p2),
            ("NIP sprzedawcy", nip_sprz), ("NIP nabywcy", nip_nab),
        ) if not wartosc]
        if braki:
            print(f"UWAGA: pomijam {plik} - brak: {', '.join(braki)}.", file=sys.stderr)
            continue
        faktury.append(FakturaPierwotna(
            nr_ksef=nr_ksef, nr_faktury=p2, data_wystawienia=p1,
            nip_sprzedawcy=nip_sprz, nazwa_sprzedawcy=nazwa_sprz,
            nip_nabywcy=nip_nab, nazwa_nabywcy=nazwa_nab,
        ))
    return faktury


# ---------------------------------------------------------------------------
# Konfiguracja generacji
# ---------------------------------------------------------------------------


@dataclass
class Konfiguracja:
    ilosc: int = 10
    katalog: Path = Path("faktury_wyjsciowe")
    podfoldery: bool = True       # faktury trafiają do <katalog>/RRRRMMDD_NNN (data + iteracja uruchomienia)
    nip_sprzedawcy: str = "1111111111"
    nazwa_sprzedawcy: str = "Testowy Sprzedawca Sp. z o.o."
    adres_sprzedawcy: str = "ul. Testowa 1, 00-001 Warszawa"
    plik_sprzedawcow: Path | None = None
    sprzedawcy: list[Dluznik] = field(default_factory=list)
    nip_nabywcy: str = "2222222222"
    nazwa_nabywcy: str = "Testowy Nabywca S.A."
    adres_nabywcy: str = "ul. Przykładowa 2, 00-002 Kraków"
    plik_dluznikow: Path | None = None
    dluznicy: list[Dluznik] = field(default_factory=list)
    ignoruj_bledne_nipy: bool = False   # --ignoruj-bledne-nipy: pomijaj niepoprawne NIP-y z plików zamiast przerywać
    rola_podmiot3: int | None = 1
    nip_podmiot3: str = "3333333333"
    nazwa_podmiot3: str = "Testowy Faktor S.A."
    adres_podmiot3: str = "ul. Faktoringowa 3, 00-003 Poznań"
    prefiks_numeru: str = ""          # pusty -> FV/RRRRMMDD/
    start_numer: int = 1
    start_hex: int | None = None      # None -> rezerwacja z pliku stanu (unikalne numery)
    plik_stanu: Path | None = None    # None -> PLIK_STANU_DOMYSLNY
    data_wystawienia: str = ""        # P_1, RRRR-MM-DD; puste -> dziś
    netto: Decimal = Decimal("100.00")
    stawka_vat: str = "23"
    waluta: str = "PLN"               # KodWaluty, kod ISO 4217
    kurs_waluty: Decimal | None = None  # kurs do przeliczenia VAT na PLN (P_14_xW); wymagany dla waluty obcej
    katalog_korygowanych: Path | None = None  # None -> faktury VAT; podany -> faktury korygujące (KOR) do faktur z tego katalogu
    przyczyna_korekty: str = "Korekta testowa"
    typ_korekty: int = 2              # 2 = skutkuje w dacie wystawienia faktury korygującej
    rozne_kwoty: bool = False
    linie: int = 1
    termin_platnosci_dni: int = 30
    bez_platnosci: bool = False
    system_info: str = "Generator testowy KSeF FA(3)"
    nazwa_towaru: str = "Usługa testowa"
    waliduj: int = 0                  # 0 = brak, -1 = wszystkie, n>0 = próbka n
    cicho: bool = False


def sprawdz_konfiguracje(cfg: Konfiguracja) -> None:
    if cfg.ilosc < 1:
        raise SystemExit("Ilość faktur musi być >= 1.")
    if cfg.start_numer < 1:
        raise SystemExit("Początkowy numer faktury (--start-numer) musi być >= 1.")
    if cfg.start_hex is not None and cfg.start_hex < 0:
        raise SystemExit("--start-hex nie może być ujemny.")
    if cfg.linie < 1 or cfg.linie > 10000:
        raise SystemExit("Liczba linii faktury musi być w zakresie 1..10000 (limit FaWiersz w FA(3)).")
    if cfg.stawka_vat not in STAWKI_VAT:
        raise SystemExit(f"Obsługiwane stawki VAT: {', '.join(STAWKI_VAT)} (podano: {cfg.stawka_vat}).")
    if not re.fullmatch(r"[A-Z]{3}", cfg.waluta):
        raise SystemExit(f"Waluta musi być trzyliterowym kodem ISO 4217 wielkimi literami (podano: '{cfg.waluta}').")
    if cfg.waluta == "PLN":
        if cfg.kurs_waluty is not None:
            raise SystemExit("Kurs waluty ma zastosowanie tylko do faktur w walucie obcej (dla PLN pomiń --kurs-waluty).")
    else:
        if cfg.kurs_waluty is None:
            raise SystemExit(
                "Dla faktury w walucie obcej podaj kurs do przeliczenia podatku na PLN "
                "(--kurs-waluty) - jest potrzebny do pól P_14_xW i KursWaluty."
            )
        if cfg.kurs_waluty <= 0:
            raise SystemExit("Kurs waluty musi być dodatni.")
        if -cfg.kurs_waluty.as_tuple().exponent > 6:
            raise SystemExit("Kurs waluty może mieć najwyżej 6 miejsc po przecinku (typ TIlosci schematu FA(3)).")
    for etykieta, nip in (("sprzedawcy", cfg.nip_sprzedawcy), ("nabywcy", cfg.nip_nabywcy)):
        if not nip_format_poprawny(nip):
            raise SystemExit(f"NIP {etykieta} '{nip}' jest niezgodny z wzorcem NIP schematu FA(3).")
    if cfg.rola_podmiot3 is not None:
        if cfg.rola_podmiot3 not in ROLE_PODMIOT3:
            raise SystemExit(f"Rola Podmiot3 musi być jedną z: {sorted(ROLE_PODMIOT3)}.")
        if not nip_format_poprawny(cfg.nip_podmiot3):
            raise SystemExit(f"NIP podmiotu trzeciego '{cfg.nip_podmiot3}' jest niezgodny z wzorcem NIP schematu FA(3).")
    if not (0 < cfg.netto < Decimal("10000000000")):
        raise SystemExit("Kwota netto musi być dodatnia i rozsądnej wielkości.")
    if cfg.data_wystawienia:
        try:
            p1 = date.fromisoformat(cfg.data_wystawienia)
        except ValueError:
            raise SystemExit("Data wystawienia musi mieć format RRRR-MM-DD.") from None
        if not (date(2006, 1, 1) <= p1 <= date(2050, 1, 1)):
            raise SystemExit("Data wystawienia poza zakresem dopuszczanym przez schemat (2006-01-01..2050-01-01).")
    if cfg.katalog_korygowanych is not None:
        if cfg.typ_korekty not in TYPY_KOREKTY:
            raise SystemExit(f"Typ korekty musi być jedną z: {sorted(TYPY_KOREKTY)}.")
        if not cfg.przyczyna_korekty.strip():
            raise SystemExit("Przyczyna korekty nie może być pusta.")
    if cfg.ilosc > 1_000_000:
        raise SystemExit("Limit bezpieczeństwa: maksymalnie 1 000 000 faktur na jedno uruchomienie.")


# ---------------------------------------------------------------------------
# Budowa szablonu XML (kolejność elementów 1:1 ze schematem FA(3))
# ---------------------------------------------------------------------------


def _esc(tekst: str) -> str:
    """Escaping do wstawienia do szablonu: XML, potem '%' -> '%%' (szablony
    są później formatowane operatorem %, więc literalny '%' w tekście
    użytkownika zepsułby podstawienie)."""
    return escape(tekst).replace("%", "%%")


def _blok_podmiot3(cfg: Konfiguracja) -> str:
    if cfg.rola_podmiot3 is None:
        return ""
    return f"""\
  <Podmiot3>
    <DaneIdentyfikacyjne>
      <NIP>{_esc(cfg.nip_podmiot3)}</NIP>
      <Nazwa>{_esc(cfg.nazwa_podmiot3)}</Nazwa>
    </DaneIdentyfikacyjne>
    <Adres>
      <KodKraju>PL</KodKraju>
      <AdresL1>{_esc(cfg.adres_podmiot3)}</AdresL1>
    </Adres>
    <Rola>{cfg.rola_podmiot3}</Rola>
  </Podmiot3>
"""


def _blok_platnosc(cfg: Konfiguracja) -> str:
    if cfg.bez_platnosci or cfg.katalog_korygowanych is not None:
        # faktury korygujące generujemy bez sekcji Platnosc
        return ""
    if cfg.rola_podmiot3 == 1:
        # faktura z faktorem: płatność na rachunek faktora
        rachunek = nrb_z_cyframi_kontrolnymi("101050009976031234567891")
        blok_rachunku = f"""\
      <RachunekBankowyFaktora>
        <NrRB>{rachunek}</NrRB>
        <NazwaBanku>Bank Testowy S.A.</NazwaBanku>
        <OpisRachunku>Rachunek cesji faktoringowej</OpisRachunku>
      </RachunekBankowyFaktora>
"""
    else:
        rachunek = nrb_z_cyframi_kontrolnymi("102050001234567890123456")
        blok_rachunku = f"""\
      <RachunekBankowy>
        <NrRB>{rachunek}</NrRB>
        <NazwaBanku>Bank Testowy S.A.</NazwaBanku>
      </RachunekBankowy>
"""
    return f"""\
    <Platnosc>
      <TerminPlatnosci>
        <Termin>%(termin)s</Termin>
      </TerminPlatnosci>
      <FormaPlatnosci>6</FormaPlatnosci>
{blok_rachunku}\
    </Platnosc>
"""


def zbuduj_szablony(cfg: Konfiguracja, data_wytworzenia: str) -> tuple[str, str]:
    """Zwraca (szablon_faktury, szablon_wiersza).

    Pola zmienne per faktura: %(nip_sprzedawcy)s, %(nazwa_sprzedawcy)s,
    %(nip_nabywcy)s, %(nazwa_nabywcy)s, %(p2)s, %(p13)s, %(p14)s, %(p14w)s
    (tylko waluta obca), %(p15)s, %(termin)s, %(wiersze)s, %(nr_ksef)s,
    %(opis_data_wystawienia)s, %(opis_czas_przyjecia)s oraz dla faktur
    korygujących %(data_korygowanej)s, %(nr_fa_korygowanej)s,
    %(nr_ksef_korygowanej)s.
    Pola zmienne per wiersz: %(nr)s, %(netto)s.
    """
    p13_el, p14_el = STAWKI_VAT[cfg.stawka_vat]

    # dla waluty obcej: kurs na pozycjach (FaWiersz/KursWaluty) oraz kwota
    # podatku przeliczona na PLN (Fa/P_14_xW, art. 106e ust. 11 ustawy)
    waluta_obca = cfg.waluta != "PLN"
    kurs_wiersz = (f"      <KursWaluty>{format(cfg.kurs_waluty, 'f')}</KursWaluty>\n"
                   if waluta_obca else "")
    p14w_blok = f"    <{p14_el}W>%(p14w)s</{p14_el}W>\n" if waluta_obca else ""

    # dla faktur korygujących: RodzajFaktury=KOR plus sekcja z danymi faktury
    # korygowanej (kolejność elementów 1:1 ze schematem FA(3))
    if cfg.katalog_korygowanych is not None:
        blok_rodzaju = f"""\
    <RodzajFaktury>KOR</RodzajFaktury>
    <PrzyczynaKorekty>{_esc(cfg.przyczyna_korekty)}</PrzyczynaKorekty>
    <TypKorekty>{cfg.typ_korekty}</TypKorekty>
    <DaneFaKorygowanej>
      <DataWystFaKorygowanej>%(data_korygowanej)s</DataWystFaKorygowanej>
      <NrFaKorygowanej>%(nr_fa_korygowanej)s</NrFaKorygowanej>
      <NrKSeF>1</NrKSeF>
      <NrKSeFFaKorygowanej>%(nr_ksef_korygowanej)s</NrKSeFFaKorygowanej>
    </DaneFaKorygowanej>
"""
    else:
        blok_rodzaju = "    <RodzajFaktury>VAT</RodzajFaktury>\n"

    szablon_wiersza = f"""\
    <FaWiersz>
      <NrWierszaFa>%(nr)s</NrWierszaFa>
      <P_7>{_esc(cfg.nazwa_towaru)}</P_7>
      <P_8A>szt.</P_8A>
      <P_8B>1</P_8B>
      <P_9A>%(netto)s</P_9A>
      <P_11>%(netto)s</P_11>
      <P_12>{cfg.stawka_vat}</P_12>
{kurs_wiersz}    </FaWiersz>
"""

    szablon_faktury = f"""\
<?xml version="1.0" encoding="UTF-8"?>
<Faktura xmlns="{NAMESPACE_FA3}">
  <Naglowek>
    <KodFormularza kodSystemowy="FA (3)" wersjaSchemy="1-0E">FA</KodFormularza>
    <WariantFormularza>3</WariantFormularza>
    <DataWytworzeniaFa>{data_wytworzenia}</DataWytworzeniaFa>
    <SystemInfo>{_esc(cfg.system_info)}</SystemInfo>
  </Naglowek>
  <Podmiot1>
    <DaneIdentyfikacyjne>
      <NIP>%(nip_sprzedawcy)s</NIP>
      <Nazwa>%(nazwa_sprzedawcy)s</Nazwa>
    </DaneIdentyfikacyjne>
    <Adres>
      <KodKraju>PL</KodKraju>
      <AdresL1>{_esc(cfg.adres_sprzedawcy)}</AdresL1>
    </Adres>
  </Podmiot1>
  <Podmiot2>
    <DaneIdentyfikacyjne>
      <NIP>%(nip_nabywcy)s</NIP>
      <Nazwa>%(nazwa_nabywcy)s</Nazwa>
    </DaneIdentyfikacyjne>
    <Adres>
      <KodKraju>PL</KodKraju>
      <AdresL1>{_esc(cfg.adres_nabywcy)}</AdresL1>
    </Adres>
    <JST>2</JST>
    <GV>2</GV>
  </Podmiot2>
{_blok_podmiot3(cfg)}\
  <Fa>
    <KodWaluty>{cfg.waluta}</KodWaluty>
    <P_1>%(p1)s</P_1>
    <P_2>%(p2)s</P_2>
    <{p13_el}>%(p13)s</{p13_el}>
    <{p14_el}>%(p14)s</{p14_el}>
{p14w_blok}    <P_15>%(p15)s</P_15>
    <Adnotacje>
      <P_16>2</P_16>
      <P_17>2</P_17>
      <P_18>2</P_18>
      <P_18A>2</P_18A>
      <Zwolnienie>
        <P_19N>1</P_19N>
      </Zwolnienie>
      <NoweSrodkiTransportu>
        <P_22N>1</P_22N>
      </NoweSrodkiTransportu>
      <P_23>2</P_23>
      <PMarzy>
        <P_PMarzyN>1</P_PMarzyN>
      </PMarzy>
    </Adnotacje>
{blok_rodzaju}\
    <DodatkowyOpis>
      <Klucz>KSeFReferenceNumber</Klucz>
      <Wartosc>%(nr_ksef)s</Wartosc>
    </DodatkowyOpis>
    <DodatkowyOpis>
      <Klucz>InvoicingDate</Klucz>
      <Wartosc>%(opis_data_wystawienia)s</Wartosc>
    </DodatkowyOpis>
    <DodatkowyOpis>
      <Klucz>KSeFAcquisitionTimeStamp</Klucz>
      <Wartosc>%(opis_czas_przyjecia)s</Wartosc>
    </DodatkowyOpis>
%(wiersze)s\
{_blok_platnosc(cfg)}\
  </Fa>
</Faktura>
"""
    return szablon_faktury, szablon_wiersza


# ---------------------------------------------------------------------------
# Generacja
# ---------------------------------------------------------------------------

_GROSZ = Decimal("0.01")


@dataclass
class WynikGeneracji:
    ilosc: int
    katalog: Path
    pierwszy_numer_ksef: str
    ostatni_numer_ksef: str
    pierwszy_numer_faktury: str
    ostatni_numer_faktury: str
    czas_s: float
    plik_stanu: Path


def generuj(cfg: Konfiguracja) -> WynikGeneracji:
    sprawdz_konfiguracje(cfg)

    teraz = datetime.now(timezone.utc)
    data_gen = teraz.strftime("%Y%m%d")
    data_wytworzenia = teraz.strftime("%Y-%m-%dT%H:%M:%SZ")
    p1 = cfg.data_wystawienia or teraz.strftime("%Y-%m-%d")
    data_terminu = date.fromisoformat(p1) + timedelta(days=cfg.termin_platnosci_dni)
    if not cfg.bez_platnosci and not (date(2016, 7, 1) <= data_terminu <= date(2050, 1, 1)):
        raise SystemExit(
            "Termin płatności (data wystawienia + --termin-platnosci-dni) wypada poza zakres "
            "2016-07-01..2050-01-01 dopuszczany przez schemat FA(3) - zmień datę wystawienia, "
            "liczbę dni terminu albo użyj --bez-platnosci."
        )
    termin = data_terminu.isoformat()
    prefiks = cfg.prefiks_numeru or (
        f"FVK/{data_gen}/" if cfg.katalog_korygowanych is not None else f"FV/{data_gen}/")
    opis_data_wystawienia = date.fromisoformat(p1).strftime("%d.%m.%Y") + " 00:00:00"
    opis_czas_przyjecia = datetime.now().strftime("%d.%m.%Y %H:%M:%S")

    plik_stanu = cfg.plik_stanu or PLIK_STANU_DOMYSLNY

    # faktury korygujące odnoszą się do wcześniej wygenerowanych faktur
    korygowane: list[FakturaPierwotna] | None = None
    if cfg.katalog_korygowanych is not None:
        if not cfg.katalog_korygowanych.is_dir():
            raise SystemExit(f"Katalog faktur korygowanych nie istnieje: {cfg.katalog_korygowanych}")
        korygowane = wczytaj_faktury_pierwotne(cfg.katalog_korygowanych)
        if not korygowane:
            raise SystemExit(f"Katalog {cfg.katalog_korygowanych} nie zawiera żadnej faktury "
                             "pierwotnej (plików *.xml wygenerowanych tym skryptem).")

    # numer KSeF zaczyna się od NIP-u sprzedawcy, więc przy pliku sprzedawców
    # każdy NIP ma własną numerację - liczniki rezerwowane osobno per NIP
    # (powtórzone NIP-y w pliku sumują się w jedną rezerwację)
    sprzedawcy = cfg.sprzedawcy
    ilu_sprzedawcow = len(sprzedawcy)
    dluznicy = cfg.dluznicy
    ilu_dluznikow = len(dluznicy)
    # przy obu plikach pary (sprzedawca, nabywca) pokrywają iloczyn
    # kartezjański: nabywca = dluznicy[i % D], sprzedawca = sprzedawcy[(i // D) % S],
    # więc każda kombinacja występuje równo często
    wszystkie_kombinacje = bool(ilu_sprzedawcow and ilu_dluznikow)
    if korygowane is not None:
        # korekta nosi numer KSeF z NIP-em sprzedawcy faktury pierwotnej,
        # więc liczniki rezerwowane są per NIP sprzedawcy faktur korygowanych
        ile_na_nip = {}
        for i in range(cfg.ilosc):
            nip = korygowane[i % len(korygowane)].nip_sprzedawcy
            ile_na_nip[nip] = ile_na_nip.get(nip, 0) + 1
        liczniki_ksef = {
            nip: zarezerwuj_zakres_ksef(plik_stanu, nip, data_gen, ile, cfg.start_hex)
            for nip, ile in ile_na_nip.items()
        }
    elif ilu_sprzedawcow:
        if wszystkie_kombinacje:
            pelne, reszta = divmod(cfg.ilosc, ilu_sprzedawcow * ilu_dluznikow)
            liczby = [pelne * ilu_dluznikow + min(max(reszta - k * ilu_dluznikow, 0), ilu_dluznikow)
                      for k in range(ilu_sprzedawcow)]
        else:
            liczby = [(cfg.ilosc - k + ilu_sprzedawcow - 1) // ilu_sprzedawcow
                      for k in range(ilu_sprzedawcow)]
        ile_na_nip: dict[str, int] = {}
        for k, sprzedawca in enumerate(sprzedawcy):
            ile_na_nip[sprzedawca.nip] = ile_na_nip.get(sprzedawca.nip, 0) + liczby[k]
        liczniki_ksef = {
            nip: zarezerwuj_zakres_ksef(plik_stanu, nip, data_gen, ile, cfg.start_hex)
            for nip, ile in ile_na_nip.items()
        }
    else:
        liczniki_ksef = {cfg.nip_sprzedawcy: zarezerwuj_zakres_ksef(
            plik_stanu, cfg.nip_sprzedawcy, data_gen, cfg.ilosc, cfg.start_hex)}

    szablon, szablon_wiersza = zbuduj_szablony(cfg, data_wytworzenia)

    stawka = Decimal(cfg.stawka_vat) / 100
    katalog_wyj = (katalog_uruchomienia(cfg.katalog, data_gen)
                   if cfg.podfoldery else cfg.katalog)
    katalog_wyj.mkdir(parents=True, exist_ok=True)

    # wartości stałe, gdy brak plików sprzedawców/dłużników
    nip_sprz = escape(cfg.nip_sprzedawcy)
    nazwa_sprz = escape(cfg.nazwa_sprzedawcy)
    nip_nab = escape(cfg.nip_nabywcy)
    nazwa_nab = escape(cfg.nazwa_nabywcy)

    # cache kwot: przy stałych kwotach liczymy raz; przy --rozne-kwoty jest
    # najwyżej 900 wariantów kwoty netto, więc też liczymy każdą raz
    kwoty_cache: dict[int, tuple[str, str, str, str, str]] = {}
    # faktury korygujące wystawiamy z kwotami ujemnymi (korekta in minus)
    znak = Decimal(-1) if korygowane is not None else Decimal(1)

    def kwoty(indeks: int) -> tuple[str, str, str, str, str]:
        wariant = (indeks % 900) if cfg.rozne_kwoty else 0
        gotowe = kwoty_cache.get(wariant)
        if gotowe is None:
            netto_linii = znak * (cfg.netto + wariant)
            suma_netto = netto_linii * cfg.linie
            vat = (suma_netto * stawka).quantize(_GROSZ, rounding=ROUND_HALF_UP)
            brutto = suma_netto + vat
            # naliczenie podatku VAT w PLN (P_14_xW) - tylko dla waluty obcej
            vat_pln = ""
            if cfg.kurs_waluty is not None:
                vat_pln = f"{(vat * cfg.kurs_waluty).quantize(_GROSZ, rounding=ROUND_HALF_UP):.2f}"
            gotowe = (f"{netto_linii:.2f}", f"{suma_netto:.2f}", f"{vat:.2f}",
                      f"{brutto:.2f}", vat_pln)
            kwoty_cache[wariant] = gotowe
        return gotowe

    def wiersze_xml(netto_linii: str) -> str:
        if cfg.linie == 1:
            return szablon_wiersza % {"nr": 1, "netto": netto_linii}
        return "".join(
            szablon_wiersza % {"nr": nr, "netto": netto_linii}
            for nr in range(1, cfg.linie + 1)
        )

    start = time.perf_counter()
    pierwszy_ksef = ostatni_ksef = ""
    pierwszy_nr = ostatni_nr = ""
    katalog = katalog_wyj

    for i in range(cfg.ilosc):
        # korekta odnosi się do kolejnej faktury pierwotnej (round-robin) i
        # przejmuje od niej sprzedawcę oraz nabywcę
        korygowana = korygowane[i % len(korygowane)] if korygowane is not None else None
        if korygowana is not None:
            nip_sprzedawcy_biezacy = korygowana.nip_sprzedawcy
            pola_sprzedawcy = (escape(korygowana.nip_sprzedawcy), escape(korygowana.nazwa_sprzedawcy))
            pola_nabywcy = (escape(korygowana.nip_nabywcy), escape(korygowana.nazwa_nabywcy))
        else:
            if ilu_sprzedawcow:
                if wszystkie_kombinacje:
                    sprzedawca = sprzedawcy[(i // ilu_dluznikow) % ilu_sprzedawcow]
                else:
                    sprzedawca = sprzedawcy[i % ilu_sprzedawcow]
                nip_sprzedawcy_biezacy = sprzedawca.nip
                pola_sprzedawcy = (escape(sprzedawca.nip), escape(sprzedawca.nazwa))
            else:
                nip_sprzedawcy_biezacy = cfg.nip_sprzedawcy
                pola_sprzedawcy = (nip_sprz, nazwa_sprz)
            if ilu_dluznikow:
                dluznik = dluznicy[i % ilu_dluznikow]
                pola_nabywcy = (escape(dluznik.nip), escape(dluznik.nazwa))
            else:
                pola_nabywcy = (nip_nab, nazwa_nab)
        nr_ksef = numer_ksef(nip_sprzedawcy_biezacy, data_gen, liczniki_ksef[nip_sprzedawcy_biezacy])
        liczniki_ksef[nip_sprzedawcy_biezacy] += 1
        nr_faktury = f"{prefiks}{cfg.start_numer + i}"
        netto_linii, suma_netto, vat, brutto, vat_pln = kwoty(i)

        xml = szablon % {
            "nip_sprzedawcy": pola_sprzedawcy[0],
            "nazwa_sprzedawcy": pola_sprzedawcy[1],
            "nip_nabywcy": pola_nabywcy[0],
            "nazwa_nabywcy": pola_nabywcy[1],
            "p1": p1,
            "p2": escape(nr_faktury),
            "p13": suma_netto,
            "p14": vat,
            "p14w": vat_pln,
            "p15": brutto,
            "termin": termin,
            "wiersze": wiersze_xml(netto_linii),
            "nr_ksef": nr_ksef,
            "opis_data_wystawienia": opis_data_wystawienia,
            "opis_czas_przyjecia": opis_czas_przyjecia,
            "data_korygowanej": korygowana.data_wystawienia if korygowana else "",
            "nr_fa_korygowanej": escape(korygowana.nr_faktury) if korygowana else "",
            "nr_ksef_korygowanej": korygowana.nr_ksef if korygowana else "",
        }

        with open(katalog / f"{nr_ksef}.xml", "w", encoding="utf-8", newline="\n") as plik:
            plik.write(xml)

        if i == 0:
            pierwszy_ksef, pierwszy_nr = nr_ksef, nr_faktury
        if not cfg.cicho and (i + 1) % 1000 == 0:
            print(f"  wygenerowano {i + 1}/{cfg.ilosc}...")

    ostatni_ksef = nr_ksef
    ostatni_nr = nr_faktury
    czas = time.perf_counter() - start

    return WynikGeneracji(
        ilosc=cfg.ilosc,
        katalog=katalog_wyj,
        pierwszy_numer_ksef=pierwszy_ksef,
        ostatni_numer_ksef=ostatni_ksef,
        pierwszy_numer_faktury=pierwszy_nr,
        ostatni_numer_faktury=ostatni_nr,
        czas_s=czas,
        plik_stanu=plik_stanu,
    )


# ---------------------------------------------------------------------------
# Walidacja XSD (wymaga lxml; schematy ładowane wyłącznie z dysku)
# ---------------------------------------------------------------------------


def zaladuj_schemat():
    try:
        from lxml import etree as ET
    except ImportError:
        raise SystemExit(
            "Walidacja XSD wymaga pakietu lxml. Zainstaluj go: pip install lxml"
        ) from None
    if not PLIK_XSD.exists():
        raise SystemExit(f"Brak pliku schematu: {PLIK_XSD}")

    class LokalnyResolver(ET.Resolver):
        def resolve(self, url, pubid, context):
            if url and "crd.gov.pl" in url:
                lokalny = KATALOG_SCHEMATU / url.rsplit("/", 1)[-1]
                if lokalny.exists():
                    return self.resolve_filename(str(lokalny), context)
            return None

    parser = ET.XMLParser(no_network=True)
    parser.resolvers.add(LokalnyResolver())
    return ET, ET.XMLSchema(ET.parse(str(PLIK_XSD), parser))


def waliduj_pliki(katalog: Path, ile: int = -1, cicho: bool = False) -> tuple[int, list[str]]:
    """Waliduje pliki *.xml w katalogu. ile=-1 -> wszystkie, n>0 -> próbka n plików.

    Zwraca (liczba_sprawdzonych, lista_bledow).
    """
    ET, schemat = zaladuj_schemat()
    pliki = sorted(katalog.glob("*.xml"))
    if not pliki:
        raise SystemExit(f"Katalog {katalog} nie zawiera plików XML.")
    if 0 < ile < len(pliki):
        krok = len(pliki) / ile
        pliki = [pliki[int(n * krok)] for n in range(ile)]
    bledy: list[str] = []
    for n, plik in enumerate(pliki, 1):
        try:
            drzewo = ET.parse(str(plik))
        except ET.XMLSyntaxError as exc:
            bledy.append(f"{plik.name}: błąd składni XML: {exc}")
            continue
        if not schemat.validate(drzewo):
            blad = schemat.error_log.last_error
            bledy.append(f"{plik.name}: {blad.message}")
        if not cicho and n % 1000 == 0:
            print(f"  zwalidowano {n}/{len(pliki)}...")
    return len(pliki), bledy


# ---------------------------------------------------------------------------
# Tryb interaktywny (kreator)
# ---------------------------------------------------------------------------


def _pytaj(pytanie: str, domyslne: str = "") -> str:
    podpowiedz = f" [{domyslne}]" if domyslne else ""
    odpowiedz = input(f"{pytanie}{podpowiedz}: ").strip()
    return odpowiedz or domyslne


def _pytaj_liczbe(pytanie: str, domyslne: str, dozwolone: set[int] | None = None) -> int:
    while True:
        surowe = _pytaj(pytanie, domyslne)
        try:
            liczba = int(surowe)
        except ValueError:
            print(f"  '{surowe}' nie jest liczbą - spróbuj ponownie.")
            continue
        if dozwolone is not None and liczba not in dozwolone:
            print(f"  dozwolone wartości: {sorted(dozwolone)} - spróbuj ponownie.")
            continue
        return liczba


def kreator() -> Konfiguracja:
    print("=== Generator faktur testowych KSeF FA(3) ===\n")
    cfg = Konfiguracja()

    cfg.ilosc = _pytaj_liczbe("Ile faktur wygenerować", "10")
    cfg.katalog = Path(_pytaj("Katalog wyjściowy", str(cfg.katalog)))

    korekty = _pytaj("Generować faktury korygujące do wcześniej wygenerowanych faktur? (t/n)", "n").lower().startswith("t")
    if korekty:
        cfg.katalog_korygowanych = Path(_pytaj("Katalog z fakturami pierwotnymi (z wcześniejszych uruchomień)"))
        cfg.przyczyna_korekty = _pytaj("Przyczyna korekty", cfg.przyczyna_korekty)
        print("Typy korekty:")
        for nr_typu, opis in TYPY_KOREKTY.items():
            print(f"  {nr_typu} - {opis}")
        cfg.typ_korekty = _pytaj_liczbe("Typ korekty", "2", set(TYPY_KOREKTY))
        print("  dane sprzedawcy i nabywcy korekty przejmą z faktur pierwotnych")

    plik_sprz = ""
    if not korekty:
        plik_sprz = _pytaj("Plik z NIP-ami sprzedawców (Enter = bez pliku, stały sprzedawca)")
    if plik_sprz:
        cfg.plik_sprzedawcow = Path(plik_sprz)
        cfg.sprzedawcy = wczytaj_dluznikow(cfg.plik_sprzedawcow, "sprzedawców", "Sprzedawca",
                                           ignoruj_bledne=cfg.ignoruj_bledne_nipy)
        print(f"  wczytano {len(cfg.sprzedawcy)} sprzedawców - będą przypisywani rotacyjnie jako sprzedawca (Podmiot1)")
    elif not korekty:
        cfg.nip_sprzedawcy = _pytaj("NIP sprzedawcy (Podmiot1)", cfg.nip_sprzedawcy)
        cfg.nazwa_sprzedawcy = _pytaj("Nazwa sprzedawcy", cfg.nazwa_sprzedawcy)

    plik = ""
    if not korekty:
        plik = _pytaj("Plik z NIP-ami dłużników (Enter = bez pliku, stały nabywca)")
    if plik or plik_sprz:
        cfg.ignoruj_bledne_nipy = _pytaj(
            "Pomijać wpisy niezgodne z wzorcem NIP (zamiast przerywać)? (t/n)", "n"
        ).lower().startswith("t")
    if plik:
        cfg.plik_dluznikow = Path(plik)
        cfg.dluznicy = wczytaj_dluznikow(cfg.plik_dluznikow,
                                         ignoruj_bledne=cfg.ignoruj_bledne_nipy)
        print(f"  wczytano {len(cfg.dluznicy)} dłużników - będą przypisywani rotacyjnie jako nabywca (Podmiot2)")
    elif not korekty:
        cfg.nip_nabywcy = _pytaj("NIP nabywcy (Podmiot2)", cfg.nip_nabywcy)
        cfg.nazwa_nabywcy = _pytaj("Nazwa nabywcy", cfg.nazwa_nabywcy)

    if _pytaj("Dodać Podmiot3? (t/n)", "t").lower().startswith("t"):
        print("Dostępne role Podmiot3:")
        for nr_roli, opis in ROLE_PODMIOT3.items():
            print(f"  {nr_roli:>2} - {opis}")
        cfg.rola_podmiot3 = _pytaj_liczbe("Rola Podmiot3", "1", set(ROLE_PODMIOT3))
        cfg.nip_podmiot3 = _pytaj("NIP podmiotu trzeciego", cfg.nip_podmiot3)
        domyslna_nazwa = "Testowy Faktor S.A." if cfg.rola_podmiot3 == 1 else "Testowy Podmiot Trzeci Sp. z o.o."
        cfg.nazwa_podmiot3 = _pytaj("Nazwa podmiotu trzeciego", domyslna_nazwa)
    else:
        cfg.rola_podmiot3 = None

    cfg.waluta = _pytaj("Waluta faktury (kod ISO 4217)", cfg.waluta).upper()
    if cfg.waluta != "PLN":
        while True:
            try:
                cfg.kurs_waluty = Decimal(_pytaj("Kurs waluty do przeliczenia podatku VAT na PLN (np. 4.3215)"))
                break
            except ArithmeticError:
                print("  niepoprawna liczba - spróbuj ponownie.")

    if _pytaj("Zwalidować wygenerowane pliki schematem XSD? (t/n)", "n").lower().startswith("t"):
        cfg.waliduj = -1
    return cfg


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def zbuduj_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="generator_ksef.py",
        description="Generator faktur testowych zgodnych ze schematem KSeF FA(3).",
        epilog="Uruchomienie bez argumentów w terminalu włącza tryb interaktywny.",
    )
    p.add_argument("--ilosc", type=int, default=10, help="liczba faktur do wygenerowania (domyślnie 10)")
    p.add_argument("--katalog", type=Path, default=Path("faktury_wyjsciowe"), help="katalog wyjściowy")
    p.add_argument("--bez-podfolderow", action="store_true",
                   help="zapisuj faktury wprost w --katalog zamiast w podkatalogu "
                        "RRRRMMDD_NNN (data + iteracja uruchomienia)")
    p.add_argument("--nip-sprzedawcy", default="1111111111", help="stały sprzedawca (gdy brak --plik-sprzedawcow)")
    p.add_argument("--nazwa-sprzedawcy", default="Testowy Sprzedawca Sp. z o.o.")
    p.add_argument("--plik-sprzedawcow", type=Path, default=None,
                   help="plik tekstowy: jeden NIP (opcjonalnie ';Nazwa') na linię; "
                        "faktury dostają te NIP-y rotacyjnie jako sprzedawcę (Podmiot1), "
                        "a numer KSeF każdej faktury zaczyna się od NIP-u jej sprzedawcy")
    p.add_argument("--nip-nabywcy", default="2222222222", help="stały nabywca (gdy brak --plik-dluznikow)")
    p.add_argument("--nazwa-nabywcy", default="Testowy Nabywca S.A.")
    p.add_argument("--plik-dluznikow", type=Path, default=None,
                   help="plik tekstowy: jeden NIP (opcjonalnie ';Nazwa') na linię; "
                        "faktury dostają te NIP-y rotacyjnie jako nabywcę")
    p.add_argument("--ignoruj-bledne-nipy", action="store_true",
                   help="nie przerywaj generacji z powodu NIP-ów niezgodnych z wzorcem "
                        "schematu w plikach sprzedawców/dłużników - takie wpisy są "
                        "pomijane z ostrzeżeniem")
    p.add_argument("--rola-podmiot3", type=int, default=1, choices=sorted(ROLE_PODMIOT3),
                   help="rola Podmiot3 (domyślnie 1 = Faktor)")
    p.add_argument("--nip-podmiot3", default="3333333333")
    p.add_argument("--nazwa-podmiot3", default="Testowy Faktor S.A.")
    p.add_argument("--bez-podmiot3", action="store_true", help="nie dodawaj sekcji Podmiot3")
    p.add_argument("--prefiks-numeru", default="", help="prefiks numeru faktury (domyślnie FV/RRRRMMDD/)")
    p.add_argument("--start-numer", type=int, default=1, help="początkowy numer sekwencji faktur")
    p.add_argument("--start-hex", default=None,
                   help="początkowa wartość (hex) części technicznej numeru KSeF; "
                        "domyślnie rezerwacja z pliku stanu gwarantująca unikalne numery "
                        "(jawna wartość omija tę gwarancję)")
    p.add_argument("--plik-stanu", type=Path, default=None,
                   help="plik stanu numeracji KSeF zapewniający niepowtarzalne numery "
                        "między uruchomieniami (domyślnie stan_numeracji_ksef.json obok skryptu)")
    p.add_argument("--data-wystawienia", default="", help="data wystawienia P_1 (RRRR-MM-DD, domyślnie dziś)")
    p.add_argument("--netto", default="100.00", help="kwota netto pojedynczej linii (domyślnie 100.00)")
    p.add_argument("--stawka-vat", default="23", choices=sorted(STAWKI_VAT), help="stawka VAT")
    p.add_argument("--waluta", default="PLN",
                   help="kod waluty faktury ISO 4217 (domyślnie PLN); dla waluty obcej wymagany --kurs-waluty")
    p.add_argument("--kurs-waluty", default=None,
                   help="kurs do przeliczenia podatku VAT na PLN, np. 4.3215 (wymagany dla waluty obcej, "
                        "maks. 6 miejsc po przecinku); wypełnia KursWaluty i pola P_14_xW")
    p.add_argument("--korekty", type=Path, default=None, metavar="KATALOG",
                   help="generuj faktury korygujące (RodzajFaktury=KOR) do faktur pierwotnych "
                        "z KATALOGU (wcześniejsze uruchomienia generatora, przeszukiwany "
                        "rekurencyjnie); każda korekta odnosi się do kolejnej faktury "
                        "pierwotnej (round-robin), przejmując jej sprzedawcę, nabywcę, numer, "
                        "datę wystawienia i numer KSeF; kwoty korekty są ujemne")
    p.add_argument("--przyczyna-korekty", default="Korekta testowa",
                   help="treść pola PrzyczynaKorekty (tryb --korekty)")
    p.add_argument("--typ-korekty", type=int, default=2, choices=sorted(TYPY_KOREKTY),
                   help="typ skutku korekty: 1 = w dacie ujęcia faktury pierwotnej, "
                        "2 = w dacie wystawienia korekty (domyślnie), 3 = w dacie innej")
    p.add_argument("--rozne-kwoty", action="store_true",
                   help="różnicuj kwoty między fakturami (deterministycznie, 900 wariantów)")
    p.add_argument("--linie", type=int, default=1, help="liczba pozycji (FaWiersz) na fakturze")
    p.add_argument("--termin-platnosci-dni", type=int, default=30)
    p.add_argument("--bez-platnosci", action="store_true", help="nie dodawaj sekcji Platnosc")
    p.add_argument("--nazwa-towaru", default="Usługa testowa")
    p.add_argument("--waliduj", nargs="?", const="wszystkie", default=None,
                   help="po generacji zwaliduj pliki schematem XSD: --waliduj (wszystkie) lub --waliduj N (próbka)")
    p.add_argument("--tylko-waliduj", action="store_true",
                   help="nie generuj; zwaliduj istniejące pliki w --katalog")
    p.add_argument("--cicho", action="store_true", help="bez komunikatów o postępie")
    return p


def konfiguracja_z_argumentow(args: argparse.Namespace) -> Konfiguracja:
    try:
        netto = Decimal(args.netto)
    except ArithmeticError:
        raise SystemExit(f"Niepoprawna kwota netto: '{args.netto}'.") from None
    if not netto.is_finite():
        raise SystemExit(f"Niepoprawna kwota netto: '{args.netto}'.")
    if netto != netto.quantize(_GROSZ):
        raise SystemExit("Kwota netto może mieć najwyżej 2 miejsca po przecinku.")

    kurs_waluty = None
    if args.kurs_waluty is not None:
        try:
            kurs_waluty = Decimal(args.kurs_waluty)
        except ArithmeticError:
            raise SystemExit(f"Niepoprawny kurs waluty: '{args.kurs_waluty}'.") from None
        if not kurs_waluty.is_finite():
            raise SystemExit(f"Niepoprawny kurs waluty: '{args.kurs_waluty}'.")

    start_hex = None
    if args.start_hex is not None:
        try:
            start_hex = int(args.start_hex, 16)
        except ValueError:
            raise SystemExit(f"--start-hex musi być liczbą szesnastkową, np. 1A2B3C (podano: '{args.start_hex}').") from None

    waliduj = 0
    if args.waliduj is not None:
        if args.waliduj == "wszystkie":
            waliduj = -1
        else:
            try:
                waliduj = int(args.waliduj)
            except ValueError:
                raise SystemExit("--waliduj przyjmuje liczbę plików próbki albo nic (wszystkie).") from None
            if waliduj < 1:
                raise SystemExit("--waliduj: liczba plików próbki musi być >= 1.")

    cfg = Konfiguracja(
        ilosc=args.ilosc,
        katalog=args.katalog,
        podfoldery=not args.bez_podfolderow,
        nip_sprzedawcy=args.nip_sprzedawcy.strip(),
        nazwa_sprzedawcy=args.nazwa_sprzedawcy,
        plik_sprzedawcow=args.plik_sprzedawcow,
        nip_nabywcy=args.nip_nabywcy.strip(),
        nazwa_nabywcy=args.nazwa_nabywcy,
        plik_dluznikow=args.plik_dluznikow,
        ignoruj_bledne_nipy=args.ignoruj_bledne_nipy,
        rola_podmiot3=None if args.bez_podmiot3 else args.rola_podmiot3,
        nip_podmiot3=args.nip_podmiot3.strip(),
        nazwa_podmiot3=args.nazwa_podmiot3,
        prefiks_numeru=args.prefiks_numeru,
        start_numer=args.start_numer,
        start_hex=start_hex,
        plik_stanu=args.plik_stanu,
        data_wystawienia=args.data_wystawienia,
        netto=netto,
        stawka_vat=args.stawka_vat,
        waluta=args.waluta.strip().upper(),
        kurs_waluty=kurs_waluty,
        katalog_korygowanych=args.korekty,
        przyczyna_korekty=args.przyczyna_korekty,
        typ_korekty=args.typ_korekty,
        rozne_kwoty=args.rozne_kwoty,
        linie=args.linie,
        termin_platnosci_dni=args.termin_platnosci_dni,
        bez_platnosci=args.bez_platnosci,
        nazwa_towaru=args.nazwa_towaru,
        waliduj=waliduj,
        cicho=args.cicho,
    )
    if cfg.plik_sprzedawcow is not None:
        if cfg.katalog_korygowanych is not None:
            raise SystemExit("Opcji --korekty nie łączy się z --plik-sprzedawcow - "
                             "dane sprzedawcy korekta przejmuje z faktury pierwotnej.")
        if not cfg.plik_sprzedawcow.exists():
            raise SystemExit(f"Plik sprzedawców nie istnieje: {cfg.plik_sprzedawcow}")
        cfg.sprzedawcy = wczytaj_dluznikow(cfg.plik_sprzedawcow, "sprzedawców", "Sprzedawca",
                                           ignoruj_bledne=cfg.ignoruj_bledne_nipy)
    if cfg.plik_dluznikow is not None:
        if cfg.katalog_korygowanych is not None:
            raise SystemExit("Opcji --korekty nie łączy się z --plik-dluznikow - "
                             "dane nabywcy korekta przejmuje z faktury pierwotnej.")
        if not cfg.plik_dluznikow.exists():
            raise SystemExit(f"Plik dłużników nie istnieje: {cfg.plik_dluznikow}")
        cfg.dluznicy = wczytaj_dluznikow(cfg.plik_dluznikow,
                                         ignoruj_bledne=cfg.ignoruj_bledne_nipy)
    return cfg


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    if not argv and sys.stdin.isatty():
        cfg = kreator()
    else:
        args = zbuduj_parser().parse_args(argv)
        if args.tylko_waliduj:
            ile, bledy = waliduj_pliki(args.katalog, cicho=args.cicho)
            return _raport_walidacji(ile, bledy)
        cfg = konfiguracja_z_argumentow(args)

    wynik = generuj(cfg)

    print(f"\nWygenerowano {wynik.ilosc} faktur w katalogu: {wynik.katalog}")
    print(f"  numery KSeF:    {wynik.pierwszy_numer_ksef}  ...  {wynik.ostatni_numer_ksef}")
    print(f"  numery faktur:  {wynik.pierwszy_numer_faktury}  ...  {wynik.ostatni_numer_faktury}")
    print(f"  plik stanu numeracji KSeF: {wynik.plik_stanu}")
    print(f"  czas: {wynik.czas_s:.2f} s ({wynik.ilosc / wynik.czas_s:.0f} faktur/s)")
    if cfg.sprzedawcy:
        print(f"  sprzedawcy: {len(cfg.sprzedawcy)} NIP-ów przypisywanych rotacyjnie")
    if cfg.dluznicy:
        print(f"  nabywcy (dłużnicy): {len(cfg.dluznicy)} NIP-ów przypisywanych rotacyjnie")
    if cfg.katalog_korygowanych is not None:
        print(f"  faktury korygujące (KOR) do faktur pierwotnych z: {cfg.katalog_korygowanych}")

    if cfg.waliduj:
        print("\nWalidacja XSD...")
        ile, bledy = waliduj_pliki(wynik.katalog, cfg.waliduj, cfg.cicho)
        return _raport_walidacji(ile, bledy)
    return 0


def _raport_walidacji(ile: int, bledy: list[str]) -> int:
    if bledy:
        print(f"BŁĘDY WALIDACJI ({len(bledy)}/{ile} plików):")
        for blad in bledy[:20]:
            print(f"  {blad}")
        if len(bledy) > 20:
            print(f"  ... i {len(bledy) - 20} kolejnych")
        return 1
    print(f"OK: wszystkie sprawdzone pliki ({ile}) są zgodne ze schematem FA(3).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
