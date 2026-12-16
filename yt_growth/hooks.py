"""Hook templates: seeded, scored per use, and evolved by crossover + pruning.

Slots {topic} is filled by the engine. {fact}, {result}, {number} are slots the
HUMAN must fill with something real: the engine never invents statistics or
results (misleading content hurts the channel and the viewers).
"""
from __future__ import annotations

import re

SEEDS = {
    "tr": {
        "question": [
            ("{topic} konusunda herkes neden yanlış yapıyor?", "Cevap 30 saniyede."),
            ("{topic} hakkında kimsenin sormadığı soru: {fact}?", "Gösteriyorum."),
            ("{topic} gerçekten işe yarıyor mu?", "Denedim, sonuç: {result}."),
        ],
        "mistake": [
            ("{topic} yaparken bu hatayı yapıyorsan dur.", "Doğrusu şu:"),
            ("{topic} konusunda yaptığım hata bana {result} kaybettirdi.", "Sen yapma."),
            ("{topic} için 3 hata var, ikincisi herkesi yanıltıyor.", "Sırayla:"),
        ],
        "contrarian": [
            ("{topic} için duyduğun en yaygın tavsiye yanlış.", "Kanıt: {fact}."),
            ("Herkes {topic} diyor ama {fact}.", "Nedenini açıklayayım."),
            ("{topic} bu yüzden işe yaramıyor.", "Düzeltmesi basit:"),
        ],
        "story": [
            ("{result} yaşadım ve her şey {topic} yüzünden başladı.", "Hikaye şöyle:"),
            ("Geçen hafta {topic} ile ilgili bir şey oldu.", "{result}."),
            ("3 gün önce {topic} denemeye başladım.", "Bugünkü durum: {result}."),
        ],
        "challenge": [
            ("{topic} challenge, Gün {number}.", "Bugünkü sonuç: {result}."),
            ("{topic}: Gün {number}, rakamlar burada.", "{result}"),
            ("Bunu {number} gün her gün yaptım: {topic}.", "Sonuç: {result}."),
        ],
        "cold_open": [
            ("Tam o an her şey değişti: {fact}.", "Şimdi başa saralım."),
            ("{result}. İşte {topic} böyle başladı.", "Sırayla anlatayım."),
            ("Ekranda {fact} yazıyordu ve kimse inanmadı.", "Neden mi?"),
        ],
        "stakes": [
            ("{topic} yüzünden {result} kaybedildi.", "Aynı hatayı sen de yapıyor olabilirsin."),
            ("Bu {topic} hatası milyonlara mal oldu.", "Ve çok basitti."),
            ("{topic} konusunda tek bir karar {result} getirdi.", "Hangisi olduğunu göstereyim."),
        ],
        "myth_bust": [
            ("{topic} hakkında bildiğin şey yanlış.", "Kanıt: {fact}."),
            ("Herkes {topic} için aynı şeyi söyler ama {fact}.", "Gerçeği göstereyim."),
            ("{topic} efsanesi aslında bir hata.", "İşte nedeni:"),
        ],
    },
    "en": {
        "question": [
            ("Why does everyone get {topic} wrong?", "The answer takes 30 seconds."),
            ("The question nobody asks about {topic}: {fact}?", "Let me show you."),
            ("Does {topic} actually work?", "I tried it. Result: {result}."),
        ],
        "mistake": [
            ("If you do this with {topic}, stop.", "Here is the right way:"),
            ("My {topic} mistake cost me {result}.", "Don't repeat it."),
            ("There are 3 {topic} mistakes, the second fools everyone.", "In order:"),
        ],
        "contrarian": [
            ("The most common {topic} advice is wrong.", "Proof: {fact}."),
            ("Everyone says {topic}, but {fact}.", "Here is why."),
            ("This is why {topic} fails for you.", "The fix is simple:"),
        ],
        "story": [
            ("I experienced {result} and it all started with {topic}.", "Here is the story:"),
            ("Something happened last week with {topic}.", "{result}."),
            ("3 days ago I started trying {topic}.", "Where it stands today: {result}."),
        ],
        "challenge": [
            ("{topic} challenge, day {number}.", "Today's result: {result}."),
            ("{topic}: day {number}, the numbers.", "{result}"),
            ("I did this every day for {number} days: {topic}.", "Result: {result}."),
        ],
        "cold_open": [
            ("That is the exact moment everything changed: {fact}.", "Let's rewind."),
            ("{result}. That is how {topic} began.", "Here is the order."),
            ("The screen said {fact} and nobody believed it.", "Why?"),
        ],
        "stakes": [
            ("{topic} cost {result}.", "You could be making the same mistake."),
            ("This {topic} error cost millions.", "And it was simple."),
            ("One {topic} decision led to {result}.", "Here is which one."),
        ],
        "myth_bust": [
            ("What you know about {topic} is wrong.", "Proof: {fact}."),
            ("Everyone says the same about {topic}, but {fact}.", "Here is the truth."),
            ("The {topic} myth is actually a mistake.", "Here is why:"),
        ],
    },
}

SLOT = re.compile(r"\{(fact|result|number)\}")
MAX_ACTIVE_PER_STYLE = 8


def seed(store, lang: str, styles: list[str]) -> int:
    if store.templates(active_only=False):
        return 0
    n = 0
    for style in styles:
        for opener, payoff in SEEDS.get(lang, SEEDS["en"]).get(style, []):
            store.add_template(style, lang, opener, payoff, "seed")
            n += 1
    return n


def render(template, topic: str) -> tuple[str, list[str]]:
    text = f'{template["opener"].replace("{topic}", topic)} {template["payoff"].replace("{topic}", topic)}'
    return text, sorted(set(SLOT.findall(text)))


def evolve(store, stats: dict, min_uses: int = 3) -> list[str]:
    """stats: template_id -> [alpha, beta, n]. Prune losers, cross the winners."""
    log = []
    by_style: dict[str, list] = {}
    for t in store.templates():
        by_style.setdefault(t["style"], []).append(t)
    for style, ts in by_style.items():
        scored = [(t, stats[t["id"]]) for t in ts if t["id"] in stats and stats[t["id"]][2] >= min_uses]
        if len(scored) >= 2:
            means = {t["id"]: s[0] / (s[0] + s[1]) for t, s in scored}
            avg = sum(means.values()) / len(means)
            for t, _ in sorted(scored, key=lambda x: means[x[0]["id"]]):
                active = [x for x in store.templates(style)]
                if len(active) <= 3:
                    break
                if means[t["id"]] < avg - 0.08:
                    store.retire_template(t["id"])
                    log.append(f'retired #{t["id"]} ({style}) mean={means[t["id"]]:.2f} < avg={avg:.2f}')
        winners = sorted((x for x in scored if x[0]["active"]), key=lambda x: -(x[1][0] / (x[1][0] + x[1][1])))[:2]
        if len(winners) == 2 and len(store.templates(style)) < MAX_ACTIVE_PER_STYLE:
            a, b = winners[0][0], winners[1][0]
            existing = {(t["opener"], t["payoff"]) for t in store.templates(style, active_only=False)}
            for opener, payoff, parent in ((a["opener"], b["payoff"], f'{a["id"]}+{b["id"]}'),
                                           (b["opener"], a["payoff"], f'{b["id"]}+{a["id"]}')):
                if (opener, payoff) not in existing and len(store.templates(style)) < MAX_ACTIVE_PER_STYLE:
                    tid = store.add_template(style, a["lang"], opener, payoff, f"cross:{parent}")
                    log.append(f"new #{tid} ({style}) = opener of {parent.split('+')[0]} + payoff of {parent.split('+')[1]}")
    return log
