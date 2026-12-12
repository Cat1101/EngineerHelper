import re
from dataclasses import dataclass, replace

from PIL import ImageDraw

Box = tuple[int, int, int, int]
REFERENCE_SIZE = (2400, 1698)
SHAFT_REVISION = (
    "8272b77318e5cd7ce2d8ba6bf9c30f19379553b08b87a5929d8fb8e8db608454"
)
VARIANT_TABLE = (1424, 1090, 1742, 1190)
COMMON_FACE = (1512, 104, 2210, 1024)
GENERAL_NOTES = (1855, 1146, 2378, 1510)


@dataclass(frozen=True)
class DrawingVariant:
    id: str
    name: str
    description: str
    masks: tuple[Box, ...]
    zones: tuple[tuple[str, Box], ...]
    length_box: Box | None
    excluded_tokens: tuple[str, ...]
    extra_text: str = ""
    view_box: Box | None = None

    def public(self):
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "view_box": self.view_box,
        }

    def conflicts(self, text):
        normalized = (
            text.casefold()
            .replace(",", ".")
            .translate(str.maketrans("мнк", "mhk"))
        )
        return any(
            re.search(rf"(?<!\w){re.escape(token)}(?!\d)", normalized)
            for token in self.excluded_tokens
        )


SHAFT_VARIANTS = (
    DrawingVariant(
        id="shaft-1",
        name="Вал 1",
        description="Рис. 1. Основной продольный вид и его сечения.",
        masks=(
            (738, 1143, 1400, 1660),
            (1479, 1320, 1720, 1545),
            VARIANT_TABLE,
            (1868, 1403, 2378, 1443),
        ),
        zones=(
            ("Рис. 1 · фланец и левая часть", (90, 62, 793, 1089)),
            ("Рис. 1 · продольный вид и общая длина", (585, 232, 1508, 1093)),
            ("Общий торцевой вид", COMMON_FACE),
            ("Технические требования", GENERAL_NOTES),
        ),
        length_box=(805, 1060, 857, 1082),
        excluded_tokens=("199.6", "137.5", "102", "35k6"),
    ),
    DrawingVariant(
        id="shaft-1-01",
        name="Вал 1-01",
        description="Рис. 2 и Ж–Ж для изменённой части. Фланец и торцевой вид общие с рис. 1.",
        masks=(
            (672, 235, 1510, 884),
            (317, 990, 739, 1055),
            (317, 1057, 1361, 1092),
            (80, 1053, 537, 1651),
            VARIANT_TABLE,
            (1868, 1175, 2379, 1253),
            (2169, 1533, 2255, 1563),
        ),
        zones=(
            ("Рис. 2 · продольный вид и сечение Ж–Ж", (723, 1144, 1724, 1662)),
            ("Рис. 1 · общий фланец", (90, 62, 674, 989)),
            ("Общий торцевой вид", COMMON_FACE),
            ("Общие требования и указания рис. 2", GENERAL_NOTES),
        ),
        length_box=(1011, 1616, 1062, 1640),
        excluded_tokens=("179.6", "m12", "45h8", "12.8"),
        extra_text=(
            "Общая часть пункта 2 для сфер фланца: азотировать 8 сфер ⌀23,5Н6, "
            "h>0,35 мм, HV>850. Указания этого пункта для изменённой части "
            "вала сверить отдельно. Основание: область sheet4."
        ),
    ),
)


def drawing_variants(source, layout=None):
    known = source.get("sha256") == SHAFT_REVISION and source.get("page") == 1
    if layout is None:
        return SHAFT_VARIANTS if known else ()
    variants = layout["variants"]
    if known:
        # Retain verified shared surfaces and existing review IDs for this revision.
        boxes = {item.name: item.view_box for item in variants}
        return tuple(
            replace(item, view_box=boxes.get(item.name))
            for item in SHAFT_VARIANTS
        )
    return variants


def select_variant(source, identity, layout=None):
    available = drawing_variants(source, layout)
    if not available and layout and layout["issue"]:
        raise ValueError(layout["issue"])
    if not available and identity is None:
        return None
    for variant in available:
        if variant.id == identity:
            return variant
    raise ValueError(
        "Выберите исполнение этого листа перед построением техпроцесса."
    )


def project_box(box, size):
    return tuple(
        int(value * size[index % 2] / REFERENCE_SIZE[index % 2] + 0.5)
        for index, value in enumerate(box)
    )


def overlaps(first, second):
    return (
        first[0] < second[2]
        and first[2] > second[0]
        and first[1] < second[3]
        and first[3] > second[1]
    )


def mask_image(image, masks):
    scoped = image.convert("RGB")
    draw = ImageDraw.Draw(scoped)
    for left, top, right, bottom in masks:
        draw.rectangle((left, top, right - 1, bottom - 1), fill="white")
    return scoped
