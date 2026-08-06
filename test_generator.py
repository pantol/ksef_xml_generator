# -*- coding: utf-8 -*-
"""Testy generatora faktur KSeF FA(3). Uruchomienie: python3 -m pytest test_generator.py -v
(albo bez pytest: python3 test_generator.py)"""

from __future__ import annotations

import re
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from generator_ksef import (
    Konfiguracja,
    crc8,
    generuj,
    losowy_poprawny_nip,
    nip_format_poprawny,
    nip_suma_kontrolna_poprawna,
    nrb_z_cyframi_kontrolnymi,
    numer_ksef,
    waliduj_pliki,
    wczytaj_dluznikow,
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


def _generuj(tmp: str, **zmiany) -> tuple:
    zmiany.setdefault("plik_stanu", Path(tmp) / "stan.json")
    cfg = Konfiguracja(katalog=Path(tmp) / "wyjscie", cicho=True, **zmiany)
    wynik = generuj(cfg)
    pliki = sorted((Path(tmp) / "wyjscie").glob("*.xml"))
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
            generuj(cfg)
            nipy = []
            for xml_plik in sorted((Path(tmp) / "wyjscie").glob("*.xml")):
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
            for katalog in ("a", "b"):
                generuj(Konfiguracja(katalog=Path(tmp) / katalog, cicho=True,
                                     ilosc=5, plik_stanu=stan))
            a = {p.stem for p in (Path(tmp) / "a").glob("*.xml")}
            b = {p.stem for p in (Path(tmp) / "b").glob("*.xml")}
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
