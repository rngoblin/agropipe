"""Case-specific arguments grounded in structured observations and research cards."""

from . import knowledge_cards, quality


# Keyed by the visible detail, not by a model-generated diagnostic label.
# The alternatives compete as explanations of the pictured object only.
# Multiple causes on the plant can coexist.
EVIDENCE = {
    # maize
    "galls_with_normal_kernels": ("corn-common-smut", "corn-head-smut", "ear grain", "gall_like", "На початке видны отдельные вздутия рядом с обычными зерновками."),
    "ear_replaced_by_dark_mass": ("corn-head-smut", "corn-common-smut", "ear", "gall_like", "Нормальное строение початка заменено тёмной массой с видимыми волокнами."),
    "long_tapered": ("corn-nclb", "corn-gls", "leaf", "spot necrosis", "На листе видно вытянутое пятно с суженными концами."),
    "vein_bounded": ("corn-gls", "corn-nclb", "leaf", "spot necrosis", "Ровные боковые границы пятна идут вдоль жилок."),
    "elongated_brown_pustules": ("corn-common-rust", "corn-southern-rust", "leaf", "pustules", "На листе видны вытянутые бурые пустулы."),
    "round_orange_pustules": ("corn-southern-rust", "corn-common-rust", "leaf", "pustules", "На листе видны мелкие округлые светло-оранжевые пустулы."),
    "coating_scattered_kernels": ("corn-fusarium-ear-rot", "corn-gibberella-ear-rot", "ear grain", "spot necrosis discoloration", "Налёт виден на разрозненных зерновках."),
    "coating_connected_from_tip": ("corn-gibberella-ear-rot", "corn-fusarium-ear-rot", "ear", "spot necrosis discoloration", "Налёт образует связную зону от верхушки початка."),
    "inner_stem_tunnel": ("corn-stem-borer", "corn-bollworm", "stem husk", "tunnel", "На вскрытой ткани виден внутренний ход."),
    "kernels_chewed_at_tip": ("corn-bollworm", "corn-stem-borer", "ear grain", "surface_loss", "На верхушке початка видны повреждённые зерновки; след совместим с питанием на початке."),
    "slender_shiny_larva": ("corn-wireworm", "corn-root-white-grub", "root", "insect", "В поле кадра видна тонкая вытянутая личинка с блестящими покровами."),
    "c_shaped_fleshy_larva": ("corn-root-white-grub", "corn-wireworm", "root", "insect", "В поле кадра видна крупная светлая личинка, согнутая дугой."),
    "colonies_with_sticky_traces": ("corn-colonial-aphids", "corn-silk-clipping-beetles", "tassel ear", "insect", "На органе видно скопление мелких особей и блестящие липкоподобные следы."),
    "clipped_silks_with_beetle": ("corn-silk-clipping-beetles", "corn-colonial-aphids", "ear", "insect", "У свежих обрывов нитей рылец виден жук."),
    "chewed_support_roots": ("corn-rootworm", "corn-storm", "root", "surface_loss", "На опорных корнях видны участки объедания ткани."),
    "stems_bent_same_direction": ("corn-storm", "corn-rootworm", "stem", "deformation", "Несколько стеблей наклонены в одном направлении; это совместимо с механической нагрузкой."),
    # sunflower
    "head_silk_and_disc_feeding": ("sunflower-head-moth", None, "head achene", "webbing", "На корзинке нити совпадают с участком утраты ткани диска или семянок."),
    "striped_larva_dark_setal_bases": ("sunflower-head-bollworm", None, "head head_back achene", "insect", "На личинке различимы продольные полосы и тёмные основания щетинок."),
    "white_growth_black_sclerotia": ("sunflower-sclerotinia-head-rot", "sunflower-rhizopus-head-rot", "head head_back", "spot necrosis", "На очаге виден белый налёт с крупными чёрными плотными включениями."),
    "fine_grey_threads_in_wound": ("sunflower-rhizopus-head-rot", "sunflower-sclerotinia-head-rot", "head head_back", "spot necrosis", "В ране различимы тонкие сероватые нити с мелкими тёмными точками."),
    "single_pith_tunnel_to_base": ("sunflower-stem-longhorn", "sunflower-stem-mordellid", "stem", "tunnel", "В сердцевине вскрытого стебля виден один продольный ход к основанию."),
    "several_sinuous_pith_tunnels": ("sunflower-stem-mordellid", "sunflower-stem-longhorn", "stem", "tunnel", "В сердцевине вскрытого стебля различимы несколько узких извилистых ходов."),
    "short_black_petiole_lesion": ("sunflower-phoma", "sunflower-phomopsis", "stem", "spot necrosis", "У крепления черешка видно короткое поверхностное чёрное пятно."),
    "long_brown_petiole_lesion": ("sunflower-phomopsis", "sunflower-phoma", "stem", "spot necrosis", "Вокруг основания черешка видно длинное бурое поражение стебля."),
    "belowground_bore": ("sunflower-wireworms", "sunflower-cutworms", "root", "tunnel", "В подземной части растения видно отверстие или ход."),
    "shoot_cut_at_soil": ("sunflower-cutworms", "sunflower-wireworms", "stem", "surface_loss", "Побег перерезан на уровне поверхности почвы."),
    "brown_powdering_pustules": ("sunflower-rust", "sunflower-septoria", "leaf", "pustules", "На листе видны отдельные выпуклые бурые пустулы с порошком."),
    "black_dots_in_pale_spot": ("sunflower-septoria", "sunflower-rust", "leaf", "spot", "В светлом центре плоского пятна видны несколько отдельных чёрных точек."),
    "dark_angular_marginal_marks": ("sunflower-alternaria", "sunflower-septoria", "leaf", "spot", "У края и между крупными жилками различимы мелкие тёмные угловатые пятна."),
    "white_coating_below_vein_chlorosis": ("sunflower-downy-mildew", "sunflower-septoria", "leaf", "spot", "На нижней стороне листа виден белый налёт под соответствующей зоной межжилкового или прижилкового осветления."),
    "beetle_on_fresh_leaf_notch": ("sunflower-beetle", "sunflower-hail", "leaf", "insect", "Жук виден у свежей выемки листа; по одному кадру питание не установлено."),
    "tears_and_impact_wounds": ("sunflower-hail", "sunflower-beetle", "leaf", "surface_loss", "На листе видны разрывы, на соседних органах того же растения — участки ударной травмы."),
    # winter wheat
    "pustule_rows": ("wheat-stripe-rust", "wheat-leaf-rust", "leaf", "pustules", "На развитом листе различимы продольные ряды пустул."),
    "pustules_scattered": ("wheat-leaf-rust", "wheat-stripe-rust", "leaf", "pustules", "На листе виден рассеянный рисунок округлых пустул."),
    "torn_elongated_stem_pustules": ("wheat-stem-rust", "wheat-leaf-rust", "stem", "pustules", "На стебле видны вытянутые пустулы и разрыв покровной ткани по краям."),
    "speckled_pale_leaf_lesion": ("wheat-septoria", "wheat-tan-spot", "leaf", "spot", "В бледной отмершей ткани листа видны несколько чёрных точек."),
    "lens_lesion_yellow_halo": ("wheat-tan-spot", "wheat-septoria", "leaf", "spot", "У линзовидного пятна видны жёлтая кайма и одиночный тёмный центр."),
    "powdery": ("wheat-powdery-mildew", "wheat-leaf-beetle", "leaf", "spot", "Виден рыхлый мучнистый материал на поверхности листа."),
    "windowpane_strips": ("wheat-leaf-beetle", "wheat-powdery-mildew", "leaf", "surface_loss", "В полосах заметна утрата поверхностной ткани и участки просвечивания."),
    "pink_coating_on_glumes": ("wheat-fusarium-head-blight", "wheat-freeze", "spike", "discoloration", "На чешуйках выбеленных колосков виден розоватый налёт."),
    "uniform_bleached_awns": ("wheat-freeze", None, "spike", "discoloration", "На нескольких колосьях виден равномерный рисунок побелевших остей."),
    "glossy_black_roots": ("wheat-take-all", None, "root", "necrosis", "На отмытых корнях различимы блестящие чёрные участки."),
    "red_larvae_under_glumes": ("wheat-spike-thrips", None, "spike", "insect", "Под раскрытыми чешуйками различимы мелкие красноватые личинки."),
    "aphids_on_spike_surface": ("wheat-spike-aphids", None, "spike", "insect", "На открытой поверхности колоса различимо скопление особей, похожих на тлю."),
    "culm_tunnel_to_base": ("wheat-stem-sawfly", "wheat-winter-fly", "stem", "tunnel", "В колосоносном стебле виден внутренний ход, направленный к основанию."),
    "central_shoot_base_entry": ("wheat-winter-fly", "wheat-stem-sawfly", "stem", "tunnel", "В основании повреждённого молодого центрального побега видно входное отверстие."),
    "puncture_on_intact_grain": ("wheat-grain-sunn-pest", "wheat-grain-chafer", "grain", "spot", "На внешне целой зерновке различим точечный след с локальным изменением окраски."),
    "grain_tissue_chewed": ("wheat-grain-chafer", "wheat-grain-sunn-pest", "grain", "surface_loss", "На зерновке видна утрата ткани с неровным краем."),
}


def appearance_context(code, organ, pattern):
    if signal := EVIDENCE.get(code):
        return organ in signal[2].split() and pattern in signal[3].split()
    return True


def comparisons(crop, finding):
    group = knowledge_cards.group_for(crop, finding)
    if group is None:
        return (), ()
    book, _ = knowledge_cards.catalog(crop)
    cards = {card["id"]: card for card in book["cards"] if card["group"] == group}
    versions, sources = [], []
    trait = finding.get("appearance")
    signal = EVIDENCE.get(trait)
    positive, negative, _, _, evidence = (
        signal if signal and appearance_context(trait, finding["organ"], finding["pattern"])
        else (None, None, "", "", "")
    )
    for code, card in sorted(cards.items()):
        relevant = negative if code == positive else positive
        alternatives = {alt["id"]: alt["distinguish"] for alt in card["alternatives"] if alt["id"] in cards}
        criterion = alternatives.get(relevant) or next(iter(alternatives.values()), None)
        if criterion is None or any(quality._TREATMENT.search(value) for value in (card["label"], criterion["text"])):
            continue
        limits = next((claim for claim in card["limitations"] if not quality._TREATMENT.search(claim["text"])), None)
        supports = evidence if code == positive else ""
        against = ()
        if code == negative:
            difference = (" Полное замещение початка на этом участке не показано."
                          if trait == "galls_with_normal_kernels" else " Этот признак лучше согласуется с другой версией.")
            against = (evidence + difference,)
        context = ("Совместимость признака не устанавливает причину повреждения." if supports or against
                   else "На присланных материалах различающий признак этой версии не установлен.")
        if limits:
            context += " " + limits["text"]
        versions.append({
            "label": card["label"], "supports": supports, "against": against, "limits": context,
            "needed": criterion["text"],
        })
        references = criterion["refs"] + (card["symptoms"][0]["refs"] if supports or against else [])
        for ref in references + (limits["refs"] if limits else []):
            source = book["sources"][ref["source"]]
            caption = f'{source["publisher"]} · {source["title"]} · {source["version"]} · {ref["locator"]}'
            sources.append((caption, source["url"]))
    return tuple(versions), tuple(dict.fromkeys(sources))
