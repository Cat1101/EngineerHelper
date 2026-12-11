import json
import math
import re
from dataclasses import dataclass

MASS_KG = re.compile(r"[0-9]{1,9}(?:[.,][0-9]{1,6})?")


@dataclass(frozen=True)
class Foundry:
    minimum_kg: float
    maximum_kg: float
    shop: str
    document: str
    page: int

    @classmethod
    def load(cls, path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        keys = {"minimum_kg", "maximum_kg", "shop", "document", "page"}
        if not isinstance(data, dict) or data.keys() != keys:
            raise ValueError("Проверьте поля диапазона литейного участка.")
        lower, upper = data["minimum_kg"], data["maximum_kg"]
        if (
            any(type(value) not in (int, float) for value in (lower, upper))
            or not 0 < lower <= upper
            or upper > 1_000_000_000
            or not math.isfinite(upper)
        ):
            raise ValueError("Проверьте границы массы отливки в килограммах.")
        if type(data["page"]) is not int or data["page"] < 1:
            raise ValueError("Укажите страницу источника диапазона.")
        for key in ("shop", "document"):
            if not isinstance(data[key], str) or not data[key].strip():
                raise ValueError(
                    "Укажите участок и документ с диапазоном массы."
                )
        return cls(**data)


def casting_mass(value):
    if not isinstance(value, str) or not MASS_KG.fullmatch(value.strip()):
        raise ValueError("Введите массу отливки числом в кг, например 8,5.")
    mass = float(value.strip().replace(",", "."))
    if mass <= 0:
        raise ValueError("Масса отливки должна быть положительной.")
    return mass


def casting_check(stock, foundry):
    value = stock.get("cast_mass_kg", "")
    if not value:
        return {
            "status": "needs_input",
            "message": "Укажите массу отливки до обработки в поле заготовки.",
        }
    mass = casting_mass(value)
    if foundry is None:
        return {
            "status": "needs_input",
            "message": "Подключите подтверждённый диапазон массы литейного участка.",
        }
    within_range = foundry.minimum_kg <= mass <= foundry.maximum_kg
    message = (
        "Масса отливки укладывается в диапазон. Уточните сплав, оснастку и припуск."
        if within_range
        else "Масса отливки вне указанного диапазона участка."
    )
    return {
        "status": "check_allowance" if within_range else "nominal_conflict",
        "message": message,
        "casting_mass_kg": mass,
        "minimum_kg": foundry.minimum_kg,
        "maximum_kg": foundry.maximum_kg,
        "source": {
            "shop": foundry.shop,
            "document": foundry.document,
            "page": foundry.page,
        },
        "evidence": [stock["region"]],
    }
