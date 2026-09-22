"""Dependency-free crop family mapping shared by deterministic stages."""
from __future__ import annotations

from pathlib import Path


# Корни, а не полные слова: значение культуры приходит от модели свободным
# текстом, и «пшеницы», «ячменя», «овса», «ржи» обязаны получать семью так же,
# как её получают «кукурузы» и «подсолнечника» (пакет 0, пункт 1б
# TASK_crop_expansion.md). До этого колосовые перечислялись именительным
# падежом, и живой кейс с культурой в косвенном терял разом семью, формулу
# урожайности и справочник.
#
# Рожь и овёс разложены на формы намеренно, корнем их брать нельзя:
#   «рож»  – содержится в «урожай», «урожайность», «рожки спорыньи»;
#   «ржа»  – в «ржавчина», это болезнь, а не культура.
# Поэтому рожь задана формами «рожь», «ржи», «рожью», покрывающими всю
# парадигму, а для овса корень «овс» оставлен с явным списком исключений:
# «овсюг» – сорняк, «овсяница» – злаковая трава, оба не культура.
#
# Ложная семья хуже отсутствующей: она молча выбирает не ту формулу
# урожайности и не тот справочник, и ничего об этом не сообщает.
CEREAL_STEMS = (
    "пшениц",
    "ячмен",
    "рожь",
    "ржи",
    "овес",
    "овс",
    "тритикале",
    "полб",
)

# Слова, в которых корень «овс» встречается, но культуры в них нет. Вырезаются
# из значения до сопоставления, а не отменяют его целиком: «пшеница, засорена
# овсюгом» – это пшеница, и семью она обязана получить.
NOT_A_CROP = ("овсюг", "овсяниц")

REFBOOK_FILES = {"подсолнечник": "sunflower.yaml", "кукуруза": "corn.yaml"}


def _normalize(crop_value: object) -> str:
    """Нижний регистр и «ё» -> «е».

    Написание «ё» в ответе модели не гарантировано: «овес» и «овёс» – одно
    и то же слово, и различать их конвейеру нечем и незачем.
    """
    return str(crop_value or "").lower().replace("ё", "е")


def crop_family(crop_value: object) -> str | None:
    value = _normalize(crop_value)
    if "подсолнечник" in value:
        return "подсолнечник"
    if "кукуруз" in value:
        return "кукуруза"
    for word in NOT_A_CROP:
        value = value.replace(word, " ")
    if any(stem in value for stem in CEREAL_STEMS):
        return "колосовые"
    return None


REFBOOK_DIR = Path(__file__).resolve().parent / "refbook"


def refbook_filename(crop_value: object) -> str | None:
    """Имя файла справочника для значения культуры либо None."""
    return REFBOOK_FILES.get(crop_family(crop_value))


def refbook_attached(crop_value: object, refbook_dir: Path | str | None = None) -> bool:
    """Подключён ли справочник этой культуры.

    Единственный источник ответа для всего конвейера: его зовёт и
    `CROPCALC.load_refbook`, и `reasoning/SCORE.py`, который пишет признак
    в `score.json`. Смотрит на диск, а не только на таблицу имён: запись,
    указывающая на отсутствующий файл, даёт «не подключён», иначе признак
    утверждал бы наличие справочника, которого нет.

    Признак служебный: он выводится из имени культуры, которое и так уезжает
    провайдеру в извлечении, и из наличия файла в нашем репозитории. Данных
    клиента он не несёт (TASK_crop_expansion.md, Р6, пункт 3).
    """
    filename = refbook_filename(crop_value)
    if not filename:
        return False
    directory = Path(refbook_dir) if refbook_dir is not None else REFBOOK_DIR
    return (directory / filename).is_file()
