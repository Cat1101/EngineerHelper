import re

TIME_FIELDS = (
    "mode_reference",
    "piece_reference",
    "setup_reference",
    "batch_size",
)


def missing_inputs(inputs):
    return [
        {"input": label, "owner": owner}
        for value, label, owner in inputs
        if not value
    ]


def time_readiness(fields, confirmed):
    batch = fields["batch_size"]
    if batch and not re.fullmatch(r"[1-9][0-9]{0,6}", batch):
        raise ValueError("Укажите размер партии целым числом от 1 до 9999999.")

    approval = (confirmed, "Подтвердить операцию и установ", "Технолог")
    piece = missing_inputs(
        (
            approval,
            (
                fields["mode_reference"],
                "Режимы и рабочий ход по каждому переходу",
                "Технолог",
            ),
            (
                fields["piece_reference"],
                "Методика Тшт и исходные минуты по составляющим",
                "Нормировщик",
            ),
        )
    )
    setup = missing_inputs(
        (
            approval,
            (
                fields["setup_reference"],
                "Состав наладки и источник минут Тпз для этого установа",
                "Нормировщик",
            ),
        )
    )
    return {
        "piece": {"missing": piece, "unit": "мин/шт."},
        "setup": {"missing": setup, "unit": "мин/партию"},
        "batch_size": int(batch) if batch else None,
    }
