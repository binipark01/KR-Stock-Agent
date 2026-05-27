import unittest

class SplitBoundaryTests(unittest.TestCase):
    def test_kr_main_does_not_import_us_router(self):
        from src import main
        self.assertFalse(hasattr(main, "build_us_mode_response"))

    def test_kr_request_modes_route_krx(self):
        from src.request_modes import infer_mode
        self.assertEqual(infer_mode("국장 수급 상위 확인"), "krx_flow_rank_scan")

if __name__ == "__main__":
    unittest.main()
