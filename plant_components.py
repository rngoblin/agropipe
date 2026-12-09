"""Какой компонент растения может опираться на какой локус (R10-H5-E).

Таблица разрешает **ссылку** и больше ничего. Она не выводит диагноза, причины,
тяжести и назначения: из того, что наблюдение на листе вправе поддержать строку
о листе, не следует ни что лист болен, ни отчего, ни что делать.

Разделение ответственности: первый проход заявляет анатомический локус по кадру
(`artifact_contracts.OBSERVATION_LOCI`), второй проход называет компонент
продукта (`PLANT_HEALTH_COMPONENTS`), а соответствие между ними – этот
детерминированный код, который читает и правит владелец. Поэтому утверждение
второго прохода принимается только там, где оно совпадает с заявленным локусом.

Отсутствующий локус не поддерживает ни один компонент: «масштаб не заявлен» –
дыра, а не значение. `почва_поверхность` – законный локус без компонента:
поверхность почвы компонентом растения не является.
"""
from __future__ import annotations

from artifact_contracts import OBSERVATION_LOCI, PLANT_HEALTH_COMPONENTS

COMPONENTS_BY_LOCUS: dict[str, frozenset[str]] = {
    "лист": frozenset({"лист", "фитосанитарное_состояние"}),
    "стебель": frozenset({"рост_и_развитие", "фитосанитарное_состояние"}),
    "корень": frozenset({"корневая_система", "фитосанитарное_состояние"}),
    # Зерно входит в генеративный орган решением владельца, отдельного локуса нет.
    "генеративный_орган": frozenset({"рост_и_развитие", "фитосанитарное_состояние"}),
    "растение_целиком": frozenset(
        {"рост_и_развитие", "выровненность_посева", "фитосанитарное_состояние"}
    ),
    "рядок_массив": frozenset({"выровненность_посева", "рост_и_развитие"}),
    "объект_на_растении": frozenset({"фитосанитарное_состояние"}),
    "почва_поверхность": frozenset(),
}


def components_for(locus: str | None) -> frozenset[str]:
    """Компоненты, которые вправе опираться на этот локус. Нет локуса – ни один."""
    if locus is None:
        return frozenset()
    return COMPONENTS_BY_LOCUS.get(locus, frozenset())


def supports(component: str, locus: str | None) -> bool:
    """Вправе ли наблюдение с этим локусом поддержать строку этого компонента."""
    return component in components_for(locus)


# Таблица обязана покрывать перечень локусов и ровно перечень компонентов:
# рассинхронизация с контрактом – это молча неработающая проверка ссылок.
_UNKNOWN_LOCI = set(COMPONENTS_BY_LOCUS) - set(OBSERVATION_LOCI)
_MISSING_LOCI = set(OBSERVATION_LOCI) - set(COMPONENTS_BY_LOCUS)
_COVERED = set().union(*COMPONENTS_BY_LOCUS.values())
if _UNKNOWN_LOCI or _MISSING_LOCI or _COVERED != set(PLANT_HEALTH_COMPONENTS):
    raise RuntimeError(
        "COMPONENTS_BY_LOCUS расходится с контрактом: "
        f"лишние локусы {sorted(_UNKNOWN_LOCI)}, пропущенные {sorted(_MISSING_LOCI)}, "
        f"компоненты {sorted(_COVERED ^ set(PLANT_HEALTH_COMPONENTS))}"
    )
del _UNKNOWN_LOCI, _MISSING_LOCI, _COVERED
