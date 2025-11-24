from newsgrab.paywall import detect_paywall


def test_detect_paywall_short_text():
    pay, reason = detect_paywall("hello world", None, 200)
    assert pay is True


def test_detect_paywall_status():
    pay, reason = detect_paywall(None, None, 403)
    assert pay is True

