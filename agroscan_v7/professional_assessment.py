"""Conservative, photo-bound differential notes for a client report."""

from . import morphology, phenology, report_differential


METHODS = {
    "growing_point": "Сопоставить верхушки растений той же фазы в изменённой и соседней зонах. Отметить целостность точки роста.",
    "ear": "Сопоставить целый початок, его основание и верхушку. Отдельно отметить изменения зерна и обёртки.",
    "husk": "Осмотреть наружную и внутреннюю стороны обёртки и соседнее зерно на том же початке.",
    "head": "Сопоставить лицевую и тыльную стороны одних и тех же корзинок. Указать участок диска, глубину изменения и состояние соседних семянок.",
    "head_back": "Сопоставить тыльную сторону корзинки с участком на её лицевой стороне. Отметить целостность обёртки и состояние ткани под пятном.",
    "achene": "Сравнить семянки из изменённой и соседней зоны той же корзинки. Для каждой пробы сохранить привязку к растению и зоне отбора.",
    "spike": "Осмотреть наружную сторону колоса и пространство за чешуйками. Сравнить с соседними колосьями той же фазы.",
    "grain": "Сопоставить изменённые и обычные зёрна с указанием положения в початке или колосе. Осмотреть поверхность и внутреннюю ткань образца.",
    "stem": "На уже повреждённых побегах сопоставить наружный след с продольным срезом стебля. Отметить начало и направление хода, если он есть.",
    "root": "Сравнить корни выкопанных растений из изменённой и соседней зоны. Различать потерю части корней, точечные отверстия и повреждение при выкопке.",
    "leaf": "Сравнить один ярус на затронутых и внешне здоровых растениях. Осмотреть обе стороны листа, край повреждения и соседние листья.",
    "tassel": "Сопоставить целую метёлку и повреждённую веточку. Отдельно осмотреть соседние листья и верхнее междоузлие.",
}


def _version(label, supports, limits, needed, *, against=()):
    return {"label": label, "supports": supports, "against": against, "limits": limits, "needed": needed}


def _versions(item, adjacent):
    pattern = item["pattern"]
    if pattern == "insect":
        traces = any(f["pattern"] in phenology.TRACE_PATTERNS for f in adjacent)
        support = "В одном кадре видны насекомое и изменение ткани на органах этого типа." if traces else (
            "Насекомое видно непосредственно на обследуемом органе.")
        return (
            _version("Питание насекомого", support, "Присутствие на органе не доказывает питание.",
                     "Совпадение свежих следов с местом питания и различимая морфология насекомого."),
            _version("Случайное присутствие или заселение после повреждения", "",
                     "Последовательность появления повреждения и насекомого неизвестна.",
                     "Сравнение с тканью без повреждения и наблюдение насекомого в месте свежего следа."),
        )
    if _lower_local_leaf(item):
        location = "у кончика" if item["location"] == "tip" else "у основания"
        indication = f"Изменение окраски или ткани нижнего яруса видно {location}."
        return (
            _version("Старение листа или локальная травма", indication,
                     "Без динамики старение и травму по фото не различить.",
                     "Сравнение того же яруса на невыкопанных растениях и состояние соседних листьев."),
            _version("Водный стресс или корневое ограничение", "",
                     "Один ракурс не показывает влагу и распределение признака по полю.",
                     "Состояние корней и влаги в симптомной и соседней зонах, совпадение с рельефом."),
            _version("Биотическое повреждение", "",
                     "Специфический признак причины для этого листа не установлен.",
                     "Сравнение границы повреждения и обратной стороны листа, повторный осмотр новых листьев."),
        )
    if pattern in ("webbing", "frass_like"):
        return (
            _version("След, связанный с присутствием насекомого", "На органе видны нити или частицы.",
                     "Вид следа сам по себе не подтверждает, кто его оставил.",
                     "Строение частиц и совпадение с видимым насекомым или свежей утратой ткани."),
            _version("Посторонний материал на поверхности", "", "Происхождение материала по фото не установлено.",
                     "Наличие хода или входного отверстия под материалом и повторяемость на соседних органах."),
        )
    if pattern in (*phenology.TRACE_PATTERNS, "deformation", "gall_like"):
        return (
            _version("Питание насекомого или иное локальное повреждение", "Видно изменение целостности или формы ткани.",
                     "Внешний след не определяет вызвавший его процесс.", "Место входа, состояние ткани под поверхностью и отдельные признаки питания."),
            _version("Механическое повреждение или изменение при росте", "", "Распределение по растениям и время появления неизвестны.",
                     "Сопоставление формы и положения признака на изменённых и соседних растениях."),
        )
    if pattern == "unfilled":
        return (
            _version("Неравномерное формирование или налив", "В кадре есть зона без нормально выполненных плодов.",
                     "По форме пустой зоны нельзя установить, на какой стадии возникло изменение.",
                     "Сравнение тканей и плодов из разных зон одного органа, сведения о цветении и об условиях налива."),
            _version("Локальная утрата части сформированной ткани", "", "Видимые края зоны не устанавливают причину утраты.",
                     "Свежие следы повреждения и состояние ткани под поверхностью."),
        )
    return (
        _version("Инфекционное поражение", "В кадре видны локальные изменения поверхности или окраски.",
                 "Пятно и изменение окраски неспецифичны.", "Форма границы, изменения на обратной стороне и динамика на новых органах."),
        _version("Физиологическое или абиотическое изменение", "", "По одному внешнему признаку нельзя подтвердить дефицит или стресс.",
                 "Совпадение с ярусом, состоянием влаги и историей полевых операций на том же участке."),
    )


def _lower_local_leaf(item):
    return (item["organ"] == "leaf" and item["pattern"] in ("discoloration", "necrosis")
            and item.get("leaf_tier") == "lower" and item["location"] in ("tip", "base"))


EXAMPLE_MARKERS = {
    "corn": {"ear": "ear", "tassel": "tassel"},
    "sunflower": {"head": "sunflower_head"},
    "winter_wheat": {"spike": "wheat_spike"},
}


def _comparison_crop(visual, item, declared_crop, observed_crop):
    if visual["crop"] != "UNKNOWN":
        return visual["crop"]
    signs = visual["crop_signs"]
    marker = EXAMPLE_MARKERS.get(declared_crop, {}).get(item["organ"])
    if (marker is not None and declared_crop == observed_crop
            and {sign["crop"] for sign in signs} == {declared_crop}
            and set(item["photos"]) <= {sign["photo"] for sign in signs if sign["marker"] == marker}):
        return declared_crop
    return "UNKNOWN"


def build(visual, *, declared_crop="UNKNOWN", observed_crop="UNKNOWN"):
    findings = phenology.same_crop_objects(visual)
    objects = []
    sources = []
    for item in findings:
        organ, pattern = item["organ"], item["pattern"]
        adjacent = [f for f in findings if f is not item and f["organ"] == organ
                    and f["location"] == item["location"] and item["location"] != "unknown" and set(f["photos"]) & set(item["photos"])]
        crop = _comparison_crop(visual, item, declared_crop, observed_crop)
        literature, references = report_differential.comparisons(crop, item)
        sources.extend(references)
        versions = _versions(item, adjacent)
        if literature:
            # Keep the distinction between presence and causation for insects.
            # For other findings the object-specific differential replaces generic versions.
            versions = (*versions, *literature) if pattern == "insect" else literature
        location = " · ".join(filter(None, (phenology.LEAF_TIERS.get(item.get("leaf_tier")),
                                           phenology.LOCATIONS[item["location"]])))
        if _lower_local_leaf(item) and visual["crop"] in morphology.reference()["crops"]:
            reference = morphology.reference()["crops"][visual["crop"]]["green"]["source"]
            sources.append(("Окраска и локальные симптомы листьев", reference))
        label = phenology.PESTS[item["pest"]] if item["pest"] else phenology.APPEARANCES.get(item.get("appearance"), phenology.PATTERNS[pattern])
        objects.append({"title": f"{phenology.ORGANS[organ].capitalize()} · {label}", "photos": tuple(item["photos"]),
                        "location": location, "confidence": item["confidence"],
                        "method": ("Осмотреть нижний ярус невыкопанных растений в нескольких точках. "
                                   "Отдельно отметить новый симптом выше по побегу." if _lower_local_leaf(item) else METHODS[organ]),
                        "traits": tuple(phenology.PEST_TRAITS[trait] for trait in item["pest_traits"]),
                        "versions": versions, "conditional_crop": bool(literature and crop != visual["crop"])})
    return tuple(objects), tuple(dict.fromkeys(sources))
