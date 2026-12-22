import cortexeye_api


def test_package_version() -> None:
    assert cortexeye_api.__version__ == "0.1.0"
