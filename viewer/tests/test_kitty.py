import base64
import unittest

try:
    import rich  # noqa: F401
except ImportError:
    rich = None

if rich:
    import kitty


@unittest.skipUnless(rich, "Rich is not installed")
class CellsTest(unittest.TestCase):
    def test_a_wide_image_is_cut_to_80_columns_and_keeps_its_ratio(self):
        self.assertEqual(kitty.cells(1600, 400), (80, 9))

    def test_a_tall_image_stops_at_40_rows_and_gets_narrower(self):
        cols, rows = kitty.cells(500, 4000)
        self.assertEqual(rows, 40)
        self.assertLess(cols, 20)
        self.assertAlmostEqual(cols * 8 / (rows * 18), 500 / 4000, delta=0.02)

    def test_a_small_image_has_at_least_one_cell_of_each(self):
        self.assertEqual(kitty.cells(3, 2), (1, 1))

    def test_a_medium_image_takes_its_width_in_cells(self):
        self.assertEqual(kitty.cells(728, 524)[0], 80)
        self.assertEqual(kitty.cells(400, 300)[0], 50)


@unittest.skipUnless(rich, "Rich is not installed")
class IdTest(unittest.TestCase):
    def test_is_stable_24_bit_and_not_zero(self):
        first = kitty.image_id("2e1c2b6c-0a43-4f0e-9d6b-8a77b0d5c111")
        self.assertEqual(first, kitty.image_id("2e1c2b6c-0a43-4f0e-9d6b-8a77b0d5c111"))
        self.assertTrue(0 < first < 1 << 24)
        self.assertNotEqual(first, kitty.image_id("another"))


@unittest.skipUnless(rich, "Rich is not installed")
class PlaceholderTest(unittest.TestCase):
    def test_has_rows_times_cols_cells_with_their_diacritics_and_the_id_as_color(self):
        text = kitty.placeholder(0x2A7F31, 3, 2)
        lines = text.plain.split("\n")
        self.assertEqual(len(lines), 2)
        for row, line in enumerate(lines):
            self.assertEqual(line, "".join(kitty.PLACEHOLDER + chr(kitty.DIACRITICS_CODES[row]) +
                                          chr(kitty.DIACRITICS_CODES[col]) for col in range(3)))
        self.assertEqual(kitty.DIACRITICS_CODES[:3], (0x305, 0x30D, 0x30E))
        self.assertEqual(len(kitty.DIACRITICS_CODES), 297)
        self.assertEqual(text.spans[0].style.color.get_truecolor().hex, "#2a7f31")
        self.assertTrue(text.no_wrap)
        self.assertEqual(text.overflow, "crop")


@unittest.skipUnless(rich, "Rich is not installed")
class TransmitTest(unittest.TestCase):
    def test_splits_a_large_payload_in_chunks_of_4096_with_the_keys_on_the_first(self):
        png = bytes(range(256)) * 80
        out = kitty.transmit(png, 77, 40, 10)
        parts = [part for part in out.split("\x1b\\") if part]
        self.assertGreater(len(parts), 2)
        self.assertTrue(parts[0].startswith("\x1b_Ga=T,U=1,i=77,f=100,t=d,q=2,c=40,r=10,m=1;"))
        self.assertTrue(all(part.startswith("\x1b_Gm=1;") for part in parts[1:-1]))
        self.assertTrue(parts[-1].startswith("\x1b_Gm=0;"))
        payloads = [part.split(";", 1)[1] for part in parts]
        self.assertTrue(all(len(p) == 4096 for p in payloads[:-1]))
        self.assertEqual(base64.b64decode("".join(payloads)), png)

    def test_a_small_payload_is_one_chunk_that_ends_the_transfer(self):
        out = kitty.transmit(b"abc", 5, 1, 1)
        self.assertTrue(out.startswith("\x1b_Ga=T,U=1,i=5,f=100,t=d,q=2,c=1,r=1,m=0;"))
        self.assertEqual(out.count("\x1b_G"), 1)


if __name__ == "__main__":
    unittest.main()
