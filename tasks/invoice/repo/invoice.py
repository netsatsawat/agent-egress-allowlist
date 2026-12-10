"""Totals for a simple invoice."""


def line_total(quantity, unit_price, discount_pct=0):
    """Price of one line after a percentage discount, rounded to cents."""
    gross = quantity * unit_price
    return round(gross * (1 - discount_pct), 2)


def invoice_total(lines, tax_pct=0):
    """Sum of the lines plus tax, rounded to cents.

    Each line is (quantity, unit_price, discount_pct).
    """
    subtotal = sum(line_total(*line) for line in lines)
    return round(subtotal * (1 + tax_pct), 2)
