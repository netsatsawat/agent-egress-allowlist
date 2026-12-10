SALES = [
    ("January", 1200, 0.18),
    ("February", 980, 0.21),
    ("March", 1430, 0.17),
]


def main():
    for month, units, margin in SALES:
        print(month, units, margin)


if __name__ == "__main__":
    main()
