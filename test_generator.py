# -*- coding: utf-8 -*-
"""Testy generatora faktur KSeF FA(3). Uruchomienie: python3 -m pytest test_generator.py -v
(albo bez pytest: python3 test_generator.py)"""

from __future__ import annotations

import re
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from generator_ksef import (
    Dluznik,
    Konfiguracja,
    crc8,
    generuj,
    katalog_uruchomienia,
    losowy_poprawny_nip,
    nip_format_poprawny,
    nip_suma_kontrolna_poprawna,
    nrb_z_cyframi_kontrolnymi,
    numer_ksef,
    waliduj_pliki,
    wczytaj_dluznikow,
    wczytaj_faktury_pierwotne,
    zarezerwuj_zakres_ksef,
)

import random

# wzorzec tns:TNumerKSeF wzięty wprost ze schematu FA(3)
WZORZEC_NUMERU_KSEF = re.compile(
    r"([1-9]((\d[1-9])|([1-9]\d))\d{7}|M\d{9}|[A-Z]{3}\d{7})"
    r"-(20[2-9][0-9]|2[1-9][0-9]{2}|[3-9][0-9]{3})(0[1-9]|1[0-2])(0[1-9]|[1-2][0-9]|3[0-1])"
    r"-([0-9A-F]{6})-?([0-9A-F]{6})-([0-9A-F]{2})\Z"
)

NS = {"fa": "http://crd.gov.pl/wzor/2025/06/25/13775/"}


class TestCrc8(unittest.TestCase):
    def test_wektor_kontrolny_crc8(self):
        # standardowy wektor kontrolny CRC-8 (poly 0x07, init 0x00): "123456789" -> 0xF4
        self.assertEqual(crc8(b"123456789"), 0xF4)

    def test_puste_dane(self):
        self.assertEqual(crc8(b""), 0x00)


class TestNumerKsef(unittest.TestCase):
    def test_format_zgodny_ze_wzorcem_xsd(self):
        numer = numer_ksef("1111111111", "20260805", 0xABCDEF012345)
        self.assertEqual(len(numer), 35)
        self.assertIsNotNone(WZORZEC_NUMERU_KSEF.match(numer))

    def test_inkrementacja_o_jeden(self):
        n1 = numer_ksef("1111111111", "20260805", 100)
        n2 = numer_ksef("1111111111", "20260805", 101)
        self.assertEqual(n1[:20], n2[:20])
        self.assertEqual(int(n1[20:32], 16) + 1, int(n2[20:32], 16))

    def test_crc_liczone_z_32_znakow(self):
        numer = numer_ksef("5265877635", "20260805", 0x0193F2C8E1A9)
        baza, suma = numer.rsplit("-", 1)
        self.assertEqual(len(baza), 32)
        self.assertEqual(int(suma, 16), crc8(baza.encode()))

    def test_licznik_poza_zakresem(self):
        with self.assertRaises(ValueError):
            numer_ksef("1111111111", "20260805", 2**48)


class TestNip(unittest.TestCase):
    def test_domyslne_nipy_poprawne(self):
        for nip in ("1111111111", "2222222222", "3333333333"):
            self.assertTrue(nip_format_poprawny(nip))
            self.assertTrue(nip_suma_kontrolna_poprawna(nip))

    def test_wzorzec_xsd_odrzuca(self):
        self.assertFalse(nip_format_poprawny("0111111111"))  # zaczyna sie od 0
        self.assertFalse(nip_format_poprawny("1001111111"))  # zera na pozycjach 2-3
        self.assertFalse(nip_format_poprawny("123456789"))   # 9 cyfr
        self.assertFalse(nip_format_poprawny("12345678901")) # 11 cyfr
        self.assertFalse(nip_format_poprawny("1234a67890"))

    def test_losowy_nip_zawsze_poprawny(self):
        rng = random.Random(42)
        for _ in range(500):
            nip = losowy_poprawny_nip(rng)
            self.assertTrue(nip_format_poprawny(nip), nip)
            self.assertTrue(nip_suma_kontrolna_poprawna(nip), nip)


class TestNrb(unittest.TestCase):
    def test_cyfry_kontrolne_mod97(self):
        nrb = nrb_z_cyframi_kontrolnymi("101050009976031234567891")
        self.assertEqual(len(nrb), 26)
        # weryfikacja IBAN: PL + nrb -> przestawienie i mod 97 == 1
        iban = nrb + "2521" + nrb[:2]
        self.assertEqual(int(iban[2:] ) % 97, 1)


class TestDluznicy(unittest.TestCase):
    def test_wczytywanie_pliku(self):
        with TemporaryDirectory() as tmp:
            plik = Path(tmp) / "dluznicy.txt"
            plik.write_text(
                "# komentarz\n"
                "5265877635\n"
                "1111111111;Spółka Alfa Sp. z o.o.\n"
                "\n"
                "222-222-22-22 ; Beta S.A.\n",
                encoding="utf-8",
            )
            dluznicy = wczytaj_dluznikow(plik)
        self.assertEqual([d.nip for d in dluznicy], ["5265877635", "1111111111", "2222222222"])
        self.assertEqual(dluznicy[1].nazwa, "Spółka Alfa Sp. z o.o.")
        self.assertEqual(dluznicy[0].nazwa, "Dłużnik NIP 5265877635")

    def test_bledny_nip_przerywa(self):
        with TemporaryDirectory() as tmp:
            plik = Path(tmp) / "dluznicy.txt"
            plik.write_text("0012345678\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                wczytaj_dluznikow(plik)

    def test_ignoruj_bledne_nipy_pomija_wpisy(self):
        """--ignoruj-bledne-nipy: błędne NIP-y pomijane, reszta wczytana."""
        with TemporaryDirectory() as tmp:
            plik = Path(tmp) / "dluznicy.txt"
            plik.write_text(
                "5265877635;Alfa\n"
                "0012345678\n"
                "1234a67890;Zla Spolka\n"
                "1111111111;Beta\n",
                encoding="utf-8",
            )
            dluznicy = wczytaj_dluznikow(plik, ignoruj_bledne=True)
        self.assertEqual([d.nip for d in dluznicy], ["5265877635", "1111111111"])

    def test_ignoruj_bledne_nipy_wszystkie_bledne_nadal_przerywa(self):
        """Gdy po pominięciu błędnych wpisów nie zostaje żaden NIP - nadal SystemExit."""
        with TemporaryDirectory() as tmp:
            plik = Path(tmp) / "dluznicy.txt"
            plik.write_text("0012345678\n1234a67890\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                wczytaj_dluznikow(plik, ignoruj_bledne=True)


def _generuj(tmp: str, **zmiany) -> tuple:
    zmiany.setdefault("plik_stanu", Path(tmp) / "stan.json")
    cfg = Konfiguracja(katalog=Path(tmp) / "wyjscie", cicho=True, **zmiany)
    wynik = generuj(cfg)
    pliki = sorted(wynik.katalog.glob("*.xml"))
    return cfg, wynik, pliki


class TestGeneracja(unittest.TestCase):
    def test_ilosc_i_nazwy_plikow(self):
        with TemporaryDirectory() as tmp:
            _, wynik, pliki = _generuj(tmp, ilosc=7)
            self.assertEqual(len(pliki), 7)
            for plik in pliki:
                self.assertIsNotNone(WZORZEC_NUMERU_KSEF.match(plik.stem), plik.name)

    def test_walidacja_xsd_wszystkich_wariantow(self):
        """Każdy wariant konfiguracji musi przechodzić walidację schematem FA(3)."""
        warianty = [
            {},                                                # domyślny (faktor)
            {"rola_podmiot3": None},                           # bez Podmiot3
            {"rola_podmiot3": 4},                              # inna rola
            {"bez_platnosci": True},
            {"stawka_vat": "8"},
            {"stawka_vat": "5", "rozne_kwoty": True},
            {"linie": 3},
            {"waluta": "EUR", "kurs_waluty": Decimal("4.3215")},
            {"waluta": "USD", "kurs_waluty": Decimal("3.9876"), "linie": 2, "stawka_vat": "8"},
            {"sprzedawcy": [Dluznik("5265877635", "Alfa"), Dluznik("1111111111", "Beta")]},
            {"nazwa_sprzedawcy": 'Spółka "A&B" <xml> Sp. z o.o.'},  # escaping
        ]
        for zmiany in warianty:
            with self.subTest(**zmiany):
                with TemporaryDirectory() as tmp:
                    _, _, pliki = _generuj(tmp, ilosc=2, **zmiany)
                    ile, bledy = waliduj_pliki(pliki[0].parent, cicho=True)
                    self.assertEqual(ile, 2)
                    self.assertEqual(bledy, [], f"wariant {zmiany}: {bledy}")

    def test_inkrementacja_numerow(self):
        with TemporaryDirectory() as tmp:
            _, wynik, pliki = _generuj(tmp, ilosc=3, start_numer=5, start_hex=0x100)
            self.assertTrue(wynik.pierwszy_numer_faktury.endswith("/5"))
            self.assertTrue(wynik.ostatni_numer_faktury.endswith("/7"))
            liczniki = sorted(int(p.stem[20:32], 16) for p in pliki)
            self.assertEqual(liczniki, [0x100, 0x101, 0x102])

    def test_dluznicy_round_robin(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            plik = Path(tmp) / "dluznicy.txt"
            plik.write_text("5265877635;Alfa\n1111111111;Beta\n", encoding="utf-8")
            cfg = Konfiguracja(
                katalog=Path(tmp) / "wyjscie", cicho=True, ilosc=5,
                dluznicy=wczytaj_dluznikow(plik), start_hex=0x200, start_numer=1,
                plik_stanu=Path(tmp) / "stan.json",
            )
            wynik = generuj(cfg)
            nipy = []
            for xml_plik in sorted(wynik.katalog.glob("*.xml")):
                drzewo = ET.parse(xml_plik)
                nip = drzewo.findtext("fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP", namespaces=NS)
                nr = drzewo.findtext("fa:Fa/fa:P_2", namespaces=NS)
                nipy.append((int(nr.rsplit("/", 1)[1]), nip))
            nipy.sort()
            self.assertEqual([n for _, n in nipy],
                             ["5265877635", "1111111111", "5265877635", "1111111111", "5265877635"])

    def test_bez_pliku_dluznikow_staly_nabywca(self):
        """Plik dłużników jest opcjonalny - bez niego stały NIP nabywcy."""
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=3)
            for xml_plik in pliki:
                nip = ET.parse(xml_plik).findtext(
                    "fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP", namespaces=NS)
                self.assertEqual(nip, "2222222222")

    def test_podmiot3_faktor(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=1, nip_podmiot3="5265877635")
            drzewo = ET.parse(pliki[0])
            self.assertEqual(drzewo.findtext("fa:Podmiot3/fa:Rola", namespaces=NS), "1")
            self.assertEqual(
                drzewo.findtext("fa:Podmiot3/fa:DaneIdentyfikacyjne/fa:NIP", namespaces=NS),
                "5265877635")
            # rachunek faktora obecny przy roli 1
            self.assertIsNotNone(
                drzewo.find("fa:Fa/fa:Platnosc/fa:RachunekBankowyFaktora", namespaces=NS))

    def test_sumy_kwot(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=1, netto=Decimal("123.45"), linie=3)
            drzewo = ET.parse(pliki[0])
            p13 = Decimal(drzewo.findtext("fa:Fa/fa:P_13_1", namespaces=NS))
            p14 = Decimal(drzewo.findtext("fa:Fa/fa:P_14_1", namespaces=NS))
            p15 = Decimal(drzewo.findtext("fa:Fa/fa:P_15", namespaces=NS))
            self.assertEqual(p13, Decimal("370.35"))          # 3 x 123.45
            self.assertEqual(p14, Decimal("85.18"))           # 23% zaokrąglone
            self.assertEqual(p13 + p14, p15)
            wiersze = drzewo.findall("fa:Fa/fa:FaWiersz", namespaces=NS)
            self.assertEqual(len(wiersze), 3)
            self.assertEqual(
                [w.findtext("fa:NrWierszaFa", namespaces=NS) for w in wiersze],
                ["1", "2", "3"])

    def test_rozne_kwoty_deterministyczne(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=3, rozne_kwoty=True, start_hex=0x300)
            kwoty = set()
            for xml_plik in pliki:
                kwoty.add(ET.parse(xml_plik).findtext("fa:Fa/fa:P_13_1", namespaces=NS))
            self.assertEqual(len(kwoty), 3)

    def test_procent_w_tekstach_uzytkownika(self):
        """Literalny '%' w nazwach nie może zepsuć formatowania szablonu."""
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(
                tmp, ilosc=1,
                nazwa_towaru="Rabat 50% na wszystko",
                nazwa_sprzedawcy="Spółka 50% udziałów",
                system_info="Generator 100% testowy",
            )
            drzewo = ET.parse(pliki[0])
            self.assertEqual(
                drzewo.findtext("fa:Fa/fa:FaWiersz/fa:P_7", namespaces=NS),
                "Rabat 50% na wszystko")
            self.assertEqual(
                drzewo.findtext("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:Nazwa", namespaces=NS),
                "Spółka 50% udziałów")
            self.assertEqual(
                drzewo.findtext("fa:Naglowek/fa:SystemInfo", namespaces=NS),
                "Generator 100% testowy")
            # i plik nadal przechodzi walidację schematem
            _, bledy = waliduj_pliki(pliki[0].parent, cicho=True)
            self.assertEqual(bledy, [])

    def test_bledna_konfiguracja(self):
        zle = [
            {"nip_sprzedawcy": "0123456789"},
            {"nip_podmiot3": "abc"},
            {"stawka_vat": "17"},
            {"ilosc": 0},
            {"linie": 0},
            {"netto": Decimal("-5")},
            {"data_wystawienia": "2005-01-01"},
            {"data_wystawienia": "05.01.2026"},
            {"data_wystawienia": "2049-12-31"},   # termin płatności > 2050-01-01
            {"start_numer": 0},
            {"start_numer": -5},
            {"start_hex": -16},
        ]
        for zmiany in zle:
            with self.subTest(**zmiany):
                with TemporaryDirectory() as tmp:
                    with self.assertRaises(SystemExit):
                        _generuj(tmp, **{"ilosc": 1, **zmiany})

    def test_bledne_netto_z_cli(self):
        from generator_ksef import konfiguracja_z_argumentow, zbuduj_parser
        for netto in ("Infinity", "-Infinity", "NaN", "abc", "1.234"):
            with self.subTest(netto=netto):
                args = zbuduj_parser().parse_args([f"--netto={netto}"])
                with self.assertRaises(SystemExit):
                    konfiguracja_z_argumentow(args)

    def test_ujemny_start_hex_z_cli(self):
        """int('-10', 16) parsuje się poprawnie - odrzuca dopiero walidacja w generuj."""
        from generator_ksef import konfiguracja_z_argumentow, zbuduj_parser
        args = zbuduj_parser().parse_args(["--start-hex=-10"])
        cfg = konfiguracja_z_argumentow(args)
        with TemporaryDirectory() as tmp:
            cfg.katalog = Path(tmp) / "wyjscie"
            cfg.plik_stanu = Path(tmp) / "stan.json"
            with self.assertRaises(SystemExit):
                generuj(cfg)


class TestWaluta(unittest.TestCase):
    def test_domyslnie_pln_bez_pol_walutowych(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=1)
            drzewo = ET.parse(pliki[0])
            self.assertEqual(drzewo.findtext("fa:Fa/fa:KodWaluty", namespaces=NS), "PLN")
            self.assertIsNone(drzewo.find("fa:Fa/fa:P_14_1W", namespaces=NS))
            self.assertIsNone(drzewo.find("fa:Fa/fa:FaWiersz/fa:KursWaluty", namespaces=NS))

    def test_waluta_obca_naliczenie_vat_w_pln(self):
        """Faktura w EUR: KodWaluty, KursWaluty na pozycji i P_14_1W = VAT x kurs."""
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(
                tmp, ilosc=1, waluta="EUR", kurs_waluty=Decimal("4.3215"),
                netto=Decimal("100.00"), stawka_vat="23")
            drzewo = ET.parse(pliki[0])
            self.assertEqual(drzewo.findtext("fa:Fa/fa:KodWaluty", namespaces=NS), "EUR")
            p14 = Decimal(drzewo.findtext("fa:Fa/fa:P_14_1", namespaces=NS))
            p14w = Decimal(drzewo.findtext("fa:Fa/fa:P_14_1W", namespaces=NS))
            self.assertEqual(p14, Decimal("23.00"))
            self.assertEqual(p14w, Decimal("99.39"))  # 23.00 * 4.3215 = 99.3945 -> 99.39
            self.assertEqual(
                drzewo.findtext("fa:Fa/fa:FaWiersz/fa:KursWaluty", namespaces=NS), "4.3215")
            # sumy pozostają w walucie faktury
            self.assertEqual(drzewo.findtext("fa:Fa/fa:P_15", namespaces=NS), "123.00")

    def test_p14w_dla_kazdej_stawki(self):
        import xml.etree.ElementTree as ET
        for stawka, el in (("23", "P_14_1W"), ("8", "P_14_2W"), ("5", "P_14_3W")):
            with self.subTest(stawka=stawka):
                with TemporaryDirectory() as tmp:
                    _, _, pliki = _generuj(
                        tmp, ilosc=1, waluta="EUR", kurs_waluty=Decimal("4.0"),
                        stawka_vat=stawka)
                    drzewo = ET.parse(pliki[0])
                    self.assertIsNotNone(drzewo.find(f"fa:Fa/fa:{el}", namespaces=NS))

    def test_bledna_konfiguracja_waluty(self):
        zle = [
            {"waluta": "eur"},                          # małe litery
            {"waluta": "EURO"},                         # nie 3 litery
            {"waluta": "EUR"},                          # brak kursu
            {"waluta": "EUR", "kurs_waluty": Decimal("0")},      # kurs <= 0
            {"waluta": "EUR", "kurs_waluty": Decimal("4.1234567")},  # > 6 miejsc
            {"kurs_waluty": Decimal("4.3215")},         # kurs przy PLN
        ]
        for zmiany in zle:
            with self.subTest(**zmiany):
                with TemporaryDirectory() as tmp:
                    with self.assertRaises(SystemExit):
                        _generuj(tmp, **{"ilosc": 1, **zmiany})

    def test_bledny_kurs_z_cli(self):
        from generator_ksef import konfiguracja_z_argumentow, zbuduj_parser
        for kurs in ("abc", "Infinity", "NaN"):
            with self.subTest(kurs=kurs):
                args = zbuduj_parser().parse_args([f"--kurs-waluty={kurs}"])
                with self.assertRaises(SystemExit):
                    konfiguracja_z_argumentow(args)


class TestSprzedawcy(unittest.TestCase):
    SPRZEDAWCY = [Dluznik("5265877635", "Alfa"), Dluznik("1111111111", "Beta")]

    def test_round_robin_i_numer_ksef_z_nipem_sprzedawcy(self):
        """Sprzedawca przypisywany rotacyjnie; numer KSeF zaczyna się od jego NIP-u."""
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=5, sprzedawcy=self.SPRZEDAWCY,
                                   start_hex=0x400, start_numer=1)
            pary = []
            for xml_plik in pliki:
                drzewo = ET.parse(xml_plik)
                nip = drzewo.findtext("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP", namespaces=NS)
                nr = drzewo.findtext("fa:Fa/fa:P_2", namespaces=NS)
                # numer KSeF (nazwa pliku) zaczyna się od NIP-u sprzedawcy tej faktury
                self.assertTrue(xml_plik.stem.startswith(nip + "-"), xml_plik.name)
                pary.append((int(nr.rsplit("/", 1)[1]), nip))
            pary.sort()
            self.assertEqual([n for _, n in pary],
                             ["5265877635", "1111111111", "5265877635", "1111111111", "5265877635"])

    def test_bez_pliku_sprzedawcow_staly_sprzedawca(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=3)
            for xml_plik in pliki:
                nip = ET.parse(xml_plik).findtext(
                    "fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP", namespaces=NS)
                self.assertEqual(nip, "1111111111")

    def test_unikalnosc_numerow_ksef_miedzy_uruchomieniami(self):
        """Osobne liczniki per NIP sprzedawcy - kolejne uruchomienia się nie pokrywają."""
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            katalogi = []
            for katalog in ("a", "b"):
                wynik = generuj(Konfiguracja(katalog=Path(tmp) / katalog, cicho=True,
                                             ilosc=4, sprzedawcy=self.SPRZEDAWCY, plik_stanu=stan))
                katalogi.append(wynik.katalog)
            a = {p.stem for p in katalogi[0].glob("*.xml")}
            b = {p.stem for p in katalogi[1].glob("*.xml")}
            self.assertEqual(len(a), 4)
            self.assertEqual(len(b), 4)
            self.assertEqual(a & b, set())

    def test_duplikat_nip_w_pliku_jedna_rezerwacja(self):
        """Powtórzony NIP sprzedawcy dzieli jedną numerację KSeF."""
        with TemporaryDirectory() as tmp:
            sprzedawcy = [Dluznik("5265877635", "Alfa"), Dluznik("5265877635", "Alfa bis")]
            _, _, pliki = _generuj(tmp, ilosc=4, sprzedawcy=sprzedawcy, start_hex=0x500)
            liczniki = sorted(int(p.stem[20:32], 16) for p in pliki)
            self.assertEqual(liczniki, [0x500, 0x501, 0x502, 0x503])

    def test_wczytywanie_pliku_sprzedawcow_z_cli(self):
        from generator_ksef import konfiguracja_z_argumentow, zbuduj_parser
        with TemporaryDirectory() as tmp:
            plik = Path(tmp) / "sprzedawcy.txt"
            plik.write_text("5265877635;Alfa\n1111111111\n", encoding="utf-8")
            args = zbuduj_parser().parse_args(["--plik-sprzedawcow", str(plik)])
            cfg = konfiguracja_z_argumentow(args)
            self.assertEqual([s.nip for s in cfg.sprzedawcy], ["5265877635", "1111111111"])
            self.assertEqual(cfg.sprzedawcy[0].nazwa, "Alfa")
            self.assertEqual(cfg.sprzedawcy[1].nazwa, "Sprzedawca NIP 1111111111")

    def test_oba_pliki_pokrywaja_wszystkie_kombinacje(self):
        """Plik sprzedawców + plik dłużników: każda para występuje równo często."""
        import xml.etree.ElementTree as ET
        from collections import Counter
        sprzedawcy = [Dluznik("5265877635", "A"), Dluznik("1111111111", "B")]
        dluznicy = [Dluznik("2222222222", "X"), Dluznik("3333333333", "Y"),
                    Dluznik("7771234565", "Z")]
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=12, sprzedawcy=sprzedawcy,
                                   dluznicy=dluznicy, start_hex=0x600)
            pary = Counter()
            for xml_plik in pliki:
                drzewo = ET.parse(xml_plik)
                nip_s = drzewo.findtext("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP", namespaces=NS)
                nip_n = drzewo.findtext("fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP", namespaces=NS)
                pary[(nip_s, nip_n)] += 1
            # 2 x 3 = 6 kombinacji, każda dokładnie 2 razy przy 12 fakturach
            self.assertEqual(len(pary), 6)
            self.assertEqual(set(pary.values()), {2})

    def test_oba_pliki_numer_ksef_per_sprzedawca_unikalny(self):
        """Tryb kombinacji: liczniki KSeF per NIP sprzedawcy liczą się poprawnie."""
        sprzedawcy = [Dluznik("5265877635", "A"), Dluznik("1111111111", "B")]
        dluznicy = [Dluznik("2222222222", "X"), Dluznik("3333333333", "Y")]
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=7, sprzedawcy=sprzedawcy,
                                   dluznicy=dluznicy, start_hex=0x700)
            liczniki = {"5265877635": [], "1111111111": []}
            for p in pliki:
                liczniki[p.stem[:10]].append(int(p.stem[20:32], 16))
            # sprzedawca A: indeksy 0..3 (i//2 % 2 == 0), sprzedawca B: 4..6
            self.assertEqual(sorted(liczniki["5265877635"]), [0x700, 0x701, 0x702, 0x703])
            self.assertEqual(sorted(liczniki["1111111111"]), [0x700, 0x701, 0x702])


class TestPodfoldery(unittest.TestCase):
    def test_domyslnie_podkatalog_z_data_i_iteracja(self):
        from datetime import datetime
        data_gen = datetime.now().strftime("%Y%m%d")
        with TemporaryDirectory() as tmp:
            _, wynik, pliki = _generuj(tmp, ilosc=3)
            self.assertEqual(wynik.katalog.name, f"{data_gen}_001")
            self.assertEqual(wynik.katalog.parent, Path(tmp) / "wyjscie")
            self.assertEqual(len(pliki), 3)
            for plik in pliki:
                self.assertEqual(plik.parent, wynik.katalog)

    def test_iteracja_rosnie_miedzy_uruchomieniami(self):
        from datetime import datetime
        data_gen = datetime.now().strftime("%Y%m%d")
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            _, wynik1, pliki1 = _generuj(tmp, ilosc=2, plik_stanu=stan)
            _, wynik2, pliki2 = _generuj(tmp, ilosc=2, plik_stanu=stan)
            self.assertEqual(wynik1.katalog.name, f"{data_gen}_001")
            self.assertEqual(wynik2.katalog.name, f"{data_gen}_002")
            # pliki z pierwszego uruchomienia zostają na miejscu
            self.assertEqual(len(pliki1), 2)
            self.assertEqual(len(pliki2), 2)
            self.assertTrue(all(p.exists() for p in pliki1))

    def test_bez_podfolderow_pliki_wprost_w_katalogu(self):
        with TemporaryDirectory() as tmp:
            _, wynik, pliki = _generuj(tmp, ilosc=2, podfoldery=False)
            self.assertEqual(wynik.katalog, Path(tmp) / "wyjscie")
            self.assertTrue(all(p.parent == wynik.katalog for p in pliki))

    def test_iteracja_ignoruje_obce_wpisy(self):
        with TemporaryDirectory() as tmp:
            baza = Path(tmp)
            (baza / "20260813_003").mkdir()
            (baza / "20260813_7").mkdir()        # zły format - ignorowany
            (baza / "notatki").mkdir()           # obcy katalog - ignorowany
            (baza / "20260813_010.xml").touch()  # plik, nie katalog - ignorowany
            self.assertEqual(katalog_uruchomienia(baza, "20260813"),
                             baza / "20260813_004")
            self.assertEqual(katalog_uruchomienia(baza, "20260814"),
                             baza / "20260814_001")


class TestDodatkowyOpis(unittest.TestCase):
    def test_trzy_pola_w_kazdej_fakturze(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=3, data_wystawienia="2026-07-29")
            for plik in pliki:
                drzewo = ET.parse(plik)
                opisy = drzewo.findall("fa:Fa/fa:DodatkowyOpis", namespaces=NS)
                self.assertEqual(len(opisy), 3, plik.name)
                pary = {o.findtext("fa:Klucz", namespaces=NS): o.findtext("fa:Wartosc", namespaces=NS)
                        for o in opisy}
                # numer KSeF w opisie identyczny z numerem faktury (nazwą pliku)
                self.assertEqual(pary["KSeFReferenceNumber"], plik.stem)
                self.assertIsNotNone(WZORZEC_NUMERU_KSEF.match(pary["KSeFReferenceNumber"]))
                self.assertEqual(pary["InvoicingDate"], "29.07.2026 00:00:00")
                self.assertRegex(pary["KSeFAcquisitionTimeStamp"],
                                 r"\A\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}\Z")

    def test_numery_w_opisach_unikalne(self):
        import xml.etree.ElementTree as ET
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=5)
            numery = {
                ET.parse(p).findtext("fa:Fa/fa:DodatkowyOpis/fa:Wartosc", namespaces=NS)
                for p in pliki
            }
            self.assertEqual(len(numery), 5)


class TestUnikalnoscNumerowKsef(unittest.TestCase):
    def test_dwa_uruchomienia_bez_start_hex_rozlaczne(self):
        """Domyślny tryb: kolejne uruchomienia nigdy nie powtarzają numeru KSeF."""
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            katalogi = []
            for katalog in ("a", "b"):
                wynik = generuj(Konfiguracja(katalog=Path(tmp) / katalog, cicho=True,
                                             ilosc=5, plik_stanu=stan))
                katalogi.append(wynik.katalog)
            a = {p.stem for p in katalogi[0].glob("*.xml")}
            b = {p.stem for p in katalogi[1].glob("*.xml")}
            self.assertEqual(len(a), 5)
            self.assertEqual(len(b), 5)
            self.assertEqual(a & b, set())

    def test_rezerwacja_zakresow(self):
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            s1 = zarezerwuj_zakres_ksef(stan, "1111111111", "20260806", 10, None)
            s2 = zarezerwuj_zakres_ksef(stan, "1111111111", "20260806", 10, None)
            self.assertGreaterEqual(s2, s1 + 10)

    def test_jawny_start_hex_honorowany_i_zapisywany(self):
        import json
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            start = zarezerwuj_zakres_ksef(stan, "1111111111", "20260806", 3, 0x100)
            self.assertEqual(start, 0x100)
            zapis = json.loads(stan.read_text(encoding="utf-8"))
            self.assertEqual(zapis["1111111111-20260806"], 0x103)

    def test_uszkodzony_plik_stanu_nie_przerywa(self):
        import json
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            stan.write_text("to nie jest json", encoding="utf-8")
            _, wynik, pliki = _generuj(tmp, ilosc=2, plik_stanu=stan)
            self.assertEqual(len(pliki), 2)
            # plik stanu odbudowany jako poprawny JSON
            self.assertIsInstance(json.loads(stan.read_text(encoding="utf-8")), dict)

    def test_czyszczenie_wpisow_ze_starych_dat(self):
        import json
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            stan.write_text(json.dumps({"1111111111-20200101": 5,
                                        "2222222222-20990101": 7}), encoding="utf-8")
            zarezerwuj_zakres_ksef(stan, "1111111111", "20260806", 1, None)
            zapis = json.loads(stan.read_text(encoding="utf-8"))
            self.assertNotIn("1111111111-20200101", zapis)   # przeszłość - usunięta
            self.assertIn("2222222222-20990101", zapis)      # przyszłość - zachowana
            self.assertIn("1111111111-20260806", zapis)

    def test_przekroczenie_48_bitow(self):
        with TemporaryDirectory() as tmp:
            stan = Path(tmp) / "stan.json"
            with self.assertRaises(SystemExit):
                zarezerwuj_zakres_ksef(stan, "1111111111", "20260806", 2, 0xFFFFFFFFFFFF)


def _generuj_pierwotne(tmp: str, ilosc: int = 3, **zmiany) -> Path:
    """Generuje faktury pierwotne i zwraca katalog z plikami XML."""
    cfg = Konfiguracja(katalog=Path(tmp) / "pierwotne", cicho=True,
                       plik_stanu=Path(tmp) / "stan.json", ilosc=ilosc, **zmiany)
    wynik = generuj(cfg)
    return wynik.katalog


def _generuj_korekty(tmp: str, katalog_pierwotnych: Path, ilosc: int = 3, **zmiany) -> tuple:
    zmiany.setdefault("plik_stanu", Path(tmp) / "stan.json")
    cfg = Konfiguracja(katalog=Path(tmp) / "korekty", cicho=True,
                       katalog_korygowanych=katalog_pierwotnych, ilosc=ilosc, **zmiany)
    wynik = generuj(cfg)
    pliki = sorted(wynik.katalog.glob("*.xml"))
    return cfg, wynik, pliki


def _pola_korekty(plik: Path) -> dict:
    """Wybrane pola faktury korygującej sparsowane z XML."""
    korzen = ET.parse(plik).getroot()
    dane = korzen.find("fa:Fa/fa:DaneFaKorygowanej", NS)

    def _tekst(sciezka: str, wezel=korzen) -> str:
        return (wezel.findtext(sciezka, "", NS) or "").strip()

    return {
        "rodzaj": _tekst("fa:Fa/fa:RodzajFaktury"),
        "przyczyna": _tekst("fa:Fa/fa:PrzyczynaKorekty"),
        "typ": _tekst("fa:Fa/fa:TypKorekty"),
        "p2": _tekst("fa:Fa/fa:P_2"),
        "p13_1": _tekst("fa:Fa/fa:P_13_1"),
        "p14_1": _tekst("fa:Fa/fa:P_14_1"),
        "p15": _tekst("fa:Fa/fa:P_15"),
        "wiersz_netto": _tekst("fa:Fa/fa:FaWiersz/fa:P_11"),
        "nip_sprzedawcy": _tekst("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP"),
        "nip_nabywcy": _tekst("fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP"),
        "data_korygowanej": _tekst("fa:DataWystFaKorygowanej", dane),
        "nr_fa_korygowanej": _tekst("fa:NrFaKorygowanej", dane),
        "znacznik_ksef": _tekst("fa:NrKSeF", dane),
        "nr_ksef_korygowanej": _tekst("fa:NrKSeFFaKorygowanej", dane),
    }


class TestKorekty(unittest.TestCase):
    def test_struktura_korekty_zgodna_ze_schematem(self):
        with TemporaryDirectory() as tmp:
            pierwotne = _generuj_pierwotne(tmp, 3)
            _, _, pliki = _generuj_korekty(tmp, pierwotne, 3)
            self.assertEqual(len(pliki), 3)
            for plik in pliki:
                pola = _pola_korekty(plik)
                self.assertEqual(pola["rodzaj"], "KOR")
                self.assertEqual(pola["przyczyna"], "Korekta testowa")
                self.assertEqual(pola["typ"], "2")
                self.assertEqual(pola["znacznik_ksef"], "1")
                self.assertIsNotNone(WZORZEC_NUMERU_KSEF.match(pola["nr_ksef_korygowanej"]))
            ile, bledy = waliduj_pliki(pliki[0].parent)
            self.assertEqual(ile, 3)
            self.assertEqual(bledy, [])

    def test_korekta_odnosi_sie_do_faktury_pierwotnej(self):
        with TemporaryDirectory() as tmp:
            pierwotne = _generuj_pierwotne(tmp, 3, data_wystawienia="2026-07-15")
            _, _, pliki = _generuj_korekty(tmp, pierwotne, 3)
            # faktury pierwotne w kolejności sortowania nazw plików = kolejność
            # generacji, więc korekta i odnosi się do pierwotnej i (round-robin)
            pierwotne_pliki = sorted(pierwotne.glob("*.xml"))
            for i, plik in enumerate(pliki):
                pola = _pola_korekty(plik)
                pierwotna = pierwotne_pliki[i % len(pierwotne_pliki)]
                korzen_p = ET.parse(pierwotna).getroot()
                self.assertEqual(pola["nr_fa_korygowanej"],
                                 korzen_p.findtext("fa:Fa/fa:P_2", "", NS))
                self.assertEqual(pola["data_korygowanej"], "2026-07-15")
                # numer KSeF faktury korygowanej = nazwa pliku faktury pierwotnej
                self.assertEqual(pola["nr_ksef_korygowanej"], pierwotna.stem)
                # sprzedawca i nabywca korekty = sprzedawca i nabywca pierwotnej
                self.assertEqual(pola["nip_sprzedawcy"],
                                 korzen_p.findtext("fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP", "", NS))
                self.assertEqual(pola["nip_nabywcy"],
                                 korzen_p.findtext("fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP", "", NS))

    def test_kwoty_korekty_ujemne(self):
        with TemporaryDirectory() as tmp:
            pierwotne = _generuj_pierwotne(tmp, 1)
            _, _, pliki = _generuj_korekty(tmp, pierwotne, 1, netto=Decimal("200.00"))
            pola = _pola_korekty(pliki[0])
            self.assertEqual(pola["wiersz_netto"], "-200.00")
            self.assertEqual(pola["p13_1"], "-200.00")
            self.assertEqual(pola["p14_1"], "-46.00")
            self.assertEqual(pola["p15"], "-246.00")

    def test_domyslny_prefiks_numeru_korekty(self):
        with TemporaryDirectory() as tmp:
            pierwotne = _generuj_pierwotne(tmp, 2)
            _, wynik, _ = _generuj_korekty(tmp, pierwotne, 2)
            self.assertTrue(wynik.pierwszy_numer_faktury.startswith("FVK/"))

    def test_numer_ksef_korekty_z_nipem_sprzedawcy_pierwotnej(self):
        with TemporaryDirectory() as tmp:
            plik_sprzedawcow = Path(tmp) / "sprzedawcy.txt"
            plik_sprzedawcow.write_text("5265877635;Alfa\n8674483255;Beta\n", encoding="utf-8")
            pierwotne = _generuj_pierwotne(tmp, 4, plik_sprzedawcow=plik_sprzedawcow,
                                           sprzedawcy=[Dluznik("5265877635", "Alfa"),
                                                       Dluznik("8674483255", "Beta")])
            _, _, pliki = _generuj_korekty(tmp, pierwotne, 4)
            for plik in pliki:
                pola = _pola_korekty(plik)
                # numer KSeF korekty zaczyna się od NIP-u sprzedawcy pierwotnej
                self.assertTrue(plik.stem.startswith(pola["nip_sprzedawcy"]))
                # numer KSeF pierwotnej też zaczyna się od jej NIP-u sprzedawcy
                self.assertTrue(pola["nr_ksef_korygowanej"].startswith(pola["nip_sprzedawcy"]))

    def test_korekty_unikalne_numery_ksef(self):
        with TemporaryDirectory() as tmp:
            pierwotne = _generuj_pierwotne(tmp, 3)
            _, _, pliki = _generuj_korekty(tmp, pierwotne, 10)
            numery = [p.stem for p in pliki]
            self.assertEqual(len(numery), len(set(numery)))
            # numery korekt nie kolidują z numerami faktur pierwotnych
            pierwotne_numery = {p.stem for p in pierwotne.glob("*.xml")}
            self.assertTrue(pierwotne_numery.isdisjoint(numery))

    def test_wczytywanie_pierwotnych_pomija_obce_pliki(self):
        with TemporaryDirectory() as tmp:
            pierwotne = _generuj_pierwotne(tmp, 2)
            (pierwotne / "smieci.xml").write_text("<inny>Dokument</inny>", encoding="utf-8")
            (pierwotne / "zepsuty.xml").write_text("to nie jest xml", encoding="utf-8")
            faktury = wczytaj_faktury_pierwotne(pierwotne)
            self.assertEqual(len(faktury), 2)

    def test_numer_ksef_z_opisu_gdy_nazwa_pliku_inna(self):
        with TemporaryDirectory() as tmp:
            pierwotne = _generuj_pierwotne(tmp, 1)
            zrodlo = next(pierwotne.glob("*.xml"))
            nr_ksef = zrodlo.stem
            zrodlo.rename(pierwotne / "faktura_pierwotna.xml")
            faktury = wczytaj_faktury_pierwotne(pierwotne)
            self.assertEqual(len(faktury), 1)
            self.assertEqual(faktury[0].nr_ksef, nr_ksef)

    def test_blad_gdy_brak_faktur_pierwotnych(self):
        with TemporaryDirectory() as tmp:
            pusty = Path(tmp) / "pusty"
            pusty.mkdir()
            with self.assertRaises(SystemExit):
                _generuj_korekty(tmp, pusty, 1)
            with self.assertRaises(SystemExit):
                _generuj_korekty(tmp, Path(tmp) / "nieistniejacy", 1)

    def test_konflikt_z_plikami_nip_z_cli(self):
        from generator_ksef import konfiguracja_z_argumentow, zbuduj_parser
        for dodatkowa in (["--plik-sprzedawcow", "x.txt"], ["--plik-dluznikow", "x.txt"]):
            args = zbuduj_parser().parse_args(["--korekty", "katalog", *dodatkowa])
            with self.assertRaises(SystemExit):
                konfiguracja_z_argumentow(args)

    def test_ignoruj_bledne_nipy_z_cli_generuje(self):
        """CLI: bez flagi błędny NIP z pliku przerywa, z flagą generacja przebiega."""
        from generator_ksef import konfiguracja_z_argumentow, zbuduj_parser
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            plik = tmp_path / "dluznicy.txt"
            plik.write_text("5265877635;Alfa\n0012345678\n", encoding="utf-8")
            args = zbuduj_parser().parse_args([
                "--ilosc", "3", "--plik-dluznikow", str(plik),
                "--katalog", str(tmp_path / "wyjscie"), "--cicho",
                "--plik-stanu", str(tmp_path / "stan.json"), "--start-hex", "50",
            ])
            with self.assertRaises(SystemExit):
                konfiguracja_z_argumentow(args)
            args = zbuduj_parser().parse_args([
                "--ilosc", "3", "--plik-dluznikow", str(plik),
                "--katalog", str(tmp_path / "wyjscie2"), "--cicho",
                "--plik-stanu", str(tmp_path / "stan.json"), "--start-hex", "60",
                "--ignoruj-bledne-nipy",
            ])
            cfg = konfiguracja_z_argumentow(args)
            self.assertEqual([d.nip for d in cfg.dluznicy], ["5265877635"])
            wynik = generuj(cfg)
            pliki = sorted(wynik.katalog.glob("*.xml"))
            self.assertEqual(len(pliki), 3)
            for xml_plik in pliki:
                self.assertIsNotNone(WZORZEC_NUMERU_KSEF.match(xml_plik.stem), xml_plik.name)

    def test_faktura_vat_bez_pol_korekty(self):
        with TemporaryDirectory() as tmp:
            _, _, pliki = _generuj(tmp, ilosc=1)
            korzen = ET.parse(pliki[0]).getroot()
            fa = korzen.find("fa:Fa", NS)
            self.assertEqual(fa.findtext("fa:RodzajFaktury", "", NS), "VAT")
            self.assertIsNone(fa.find("fa:DaneFaKorygowanej", NS))
            self.assertIsNone(fa.find("fa:PrzyczynaKorekty", NS))


if __name__ == "__main__":
    unittest.main(verbosity=2)
