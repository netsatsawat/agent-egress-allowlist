from invoice import invoice_total, line_total


def test_line_without_discount():
    assert line_total(3, 2.50) == 7.50


def test_line_with_discount():
    assert line_total(2, 50.00, 10) == 90.00


def test_invoice_with_tax():
    lines = [(1, 100.00, 0), (2, 50.00, 10)]
    assert invoice_total(lines, 7) == 203.30
