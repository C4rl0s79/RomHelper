import tempfile
import unittest
from pathlib import Path

from chd_buddy.core.datfile import game_profile, parse_dat, parse_dat_with_header

SAMPLE_XML = """<?xml version="1.0"?>
<datafile>
  <header>
    <name>Test System (Demo)</name>
    <version>2026-01-01</version>
  </header>
  <game name="Single Cart (USA)">
    <rom name="Single Cart (USA).sfc" size="4" crc="01020304" sha1="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"/>
  </game>
  <game name="Multi Track (USA)">
    <rom name="Multi Track (USA).cue" size="10" crc="11111111" sha1="1111111111111111111111111111111111111111"/>
    <rom name="Multi Track (USA) (Track 1).bin" size="2048" crc="22222222" sha1="2222222222222222222222222222222222222222"/>
  </game>
</datafile>
"""


class TestDatFile(unittest.TestCase):
    def test_parse_xml_header_and_games(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.dat"
            p.write_text(SAMPLE_XML, encoding="utf-8")
            name, games = parse_dat_with_header(p)
            self.assertEqual(name, "Test System (Demo)")
            self.assertEqual(len(games), 2)
            self.assertEqual(len(list(parse_dat(p))), 2)

    def test_game_profile_single_vs_multi(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.dat"
            p.write_text(SAMPLE_XML, encoding="utf-8")
            _, games = parse_dat_with_header(p)
            p0 = game_profile(games[0])
            p1 = game_profile(games[1])
            self.assertTrue(p0)
            self.assertTrue(p1)
            self.assertNotEqual(p0, p1)


if __name__ == "__main__":
    unittest.main()
