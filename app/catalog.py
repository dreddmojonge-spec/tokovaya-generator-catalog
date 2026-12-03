PRODUCTS = {
    f"dg-{power}": {
        "id": f"dg-{power}",
        "name": f"Дизельный генератор ДГ-{power}",
        "power_kw": power,
    }
    for power in (30, 60, 100)
}
