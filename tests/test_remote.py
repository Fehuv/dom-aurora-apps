"""Use the same lifecycle tests in local CI and in the add-on build."""
from aurora_bt_remote.test_lifecycle import DiagnosticsTests, RemoteTests, SettingsTests

if __name__ == "__main__":
    import unittest
    unittest.main()
