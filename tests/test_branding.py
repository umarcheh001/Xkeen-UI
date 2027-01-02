from services import branding


def test_header_logo_is_opt_in_and_independent_of_custom_artwork(tmp_path):
    root = str(tmp_path)
    artwork = {"logoSrc": "/logo.png", "faviconSrc": "/icon.png"}
    assert branding.branding_get(root)["config"]["showHeaderLogo"] is False
    assert branding.sanitize(artwork)["showHeaderLogo"] is False
    assert branding.sanitize({"showHeaderLogo": "false"})["showHeaderLogo"] is False

    for enabled in (True, False):
        branding.branding_set(root, {**artwork, "showHeaderLogo": enabled})
        saved = branding.branding_get(root)["config"]
        assert saved["showHeaderLogo"] is enabled
        assert saved["logoSrc"] == artwork["logoSrc"]
        assert saved["faviconSrc"] == artwork["faviconSrc"]

    branding.branding_set(root, {"showHeaderLogo": True})
    assert branding.branding_reset(root)["config"]["showHeaderLogo"] is False
