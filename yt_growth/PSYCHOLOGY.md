# Retention psychology in yt_growth

**Goal:** high completion and replays through honest curiosity. Nobody can make a video "impossible to leave", and
this engine does not try to trick anyone: the hook may only promise what the sources deliver, and the payoff
must arrive. That is also what the algorithm rewards (viewers who stayed and were satisfied).

## What the engine does, and the idea behind it
| Mechanism in code | Idea | Evidence quality |
|---|---|---|
| Cold open, first sentence <= 10 words, no greeting (`retention.hook`) | Decision to swipe is made in the first 1-3 s; lead with the consequence | Creator guides agree; no controlled study found |
| One open loop opened in scene 1-2, closed in the last two (`retention.loop`) | Curiosity as an information gap (Loewenstein, 1994); unfinished tasks are remembered (Zeigarnik, 1927) | Curiosity theory solid in the lab; Zeigarnik replication is mixed; video effect unproven |
| Every middle scene starts with a turn ("But", "Peki", "Asıl") (`rehook`) | Resets attention at each cut; pattern interrupt | Practitioner experience |
| New visual every 2-3 s, whoosh at scene changes, number pop-ups | Novelty keeps the orienting response alive | Mixed; one small test favoured slower cuts, so cut rate is something to test, not assume |
| Strongest fact in the second-to-last scene, ending flows back to the first line, no dead air at the end | Peak-end rule (Fredrickson & Kahneman, 1993); a seamless loop drives replays (replays can push average view above 100%) | Peak-end solid; loop effect on Shorts is practitioner claim |
| Speak to the viewer, one real question (`address`) | Personalization principle (Mayer) | Solid in learning research, untested for retention |
| Short sentences, one idea per scene, one concrete fact every scene (`pacing`, `density`) | Cognitive load; specificity beats vagueness | Reasonable, partly practitioner |
| Faster narration (`tts.speed` 1.08), silence trimmed | Momentum | Practitioner |

## How it stays honest
Most of the above is hypothesis. So each video stores its rubric components, and `ytgrowth report` prints the
correlation between each component and the real reward once you have >= 8 scored videos. Components that do not
predict results on your channel can then be down-weighted in `retention.WEIGHTS`. The retention curve
(`audienceWatchRatio`) is pulled per video and mapped to the scene where most viewers left.

## What it will not do
- No fake cliffhangers, invented numbers, or fear/outrage bait (these raise short-term views and hurt trust, and on
  true-crime or tragedy topics they are harmful).
- No "watch till the end" begging lines.

## Sources consulted (practitioner-heavy; read with that in mind)
- vidIQ, "How Does the YouTube Shorts Algorithm Work": https://vidiq.com/blog/post/youtube-shorts-algorithm/
- vidIQ, "Viral Hooks for YouTube Shorts": https://vidiq.com/blog/post/viral-video-hooks-youtube-shorts/
- Open loops / curiosity gaps overview: https://blog.autonolab.com/blog/2025-08-22-open-loops-and-curiosity-gaps-the-psychology-of-binge-watching/
- Short-form video and attention (peer-reviewed, cautious conclusions): https://pmc.ncbi.nlm.nih.gov/articles/PMC12657513/
The Loewenstein, Zeigarnik, Kahneman and Mayer references are from memory and were not re-checked in this session.
