# Universal Itinerary Realism Scoring Rubric & Rules Reference

A fully generalized, zero-hardcoding evaluation reference for **any city, region, or travel plan on Earth**. Evaluates physical realism, human biological limits, spatial routing efficiency, and faithful alignment with the user's specific prompt.

---

## 1. Universal 10-Point Scorecard Architecture

| Dimension | Max Points | Invariants & Rules Evaluated |
|---|:---:|---|
| **1. Route Efficiency & Walking Minimization** | **3.5** | Zigzag ratio `<= 1.20`, no back-and-forth oscillation, max single walk leg `<= 20–25` min, total daily walk `<= 10–12` km, logical half-day neighborhood clustering. |
| **2. User Prompt & Intent Alignment** | **2.0** | Faithful delivery on user requests: pace (leisurely vs packed), special interests (foodie, art, architecture, nature), budget, travel party, and sight preference (iconic must-sees vs hidden gems). |
| **3. 3-Meal Biology & Cadence** | **2.0** | 3 distinct meals per full day (Breakfast 07:30–10:00, Lunch 12:00–14:30, Dinner 18:30–21:30), biological spacing `>= 180` minutes, automatically adapting for arrival/departure flights. |
| **4. Attraction Diversity & Anti-Fatigue** | **1.5** | Maximum 2 heavy indoor visits (major museums, intense exhibits) per day, no consecutive heavy indoor visits without an outdoor/café buffer, high category variety. |
| **5. Operating Hours, Pacing & Feasibility** | **1.0** | Zero visits during closed days/hours, dwell times scaled to attraction importance, total idle wait `<= 45` min, round-trip accommodation return feasibility. |

### Overall Rating Scale & Verdicts

- **9.0 – 10.0 / 10.0** — **Masterclass (Pass)**: Flawless physical realism, zero ping-ponging, perfect prompt fulfillment, balanced pacing and nutrition.
- **7.5 – 8.9 / 10.0** — **Realistic & Solid (Pass)**: Feasible, enjoyable for normal travelers; minor walking leg or timing tweaks recommended.
- **5.0 – 7.4 / 10.0** — **Flawed (Requires Revision)**: Noticeable physical fatigue, ping-pong transit, skipped meals, prompt misalignment, or museum burnout. Needs re-sequencing.
- **0.0 – 4.9 / 10.0** — **Unrealistic / Unviable (Fail)**: Physically impossible or exhausting (e.g. 15+ km walk, crisscrossing city multiple times, closed POIs, ignoring core user prompt).

---

## 2. Granular Dimension Rubrics

### Dimension 1: Route Efficiency & Walking Minimization (Max: 3.5 pts)
- **Zigzag Ratio** (`actual_distance / 2-opt_lower_bound`):
  - `<= 1.15`: **1.8 / 1.8 pts** (clean continuous sweep or loop).
  - `1.16–1.25`: **1.3 / 1.8 pts** (minor acceptable detour).
  - `1.26–1.40`: **0.6 / 1.8 pts** (noticeable ping-ponging across town).
  - `> 1.40`: **0.0 / 1.8 pts** (severe crisscrossing).
- **Single Walk Leg Duration**:
  - All walking legs `<= 20` min (`~1.5 km`): **1.0 / 1.0 pt**.
  - Walking leg `21–30` min without transit: **-0.3 pts per leg**.
  - Walking leg `> 30` min (`~2.5+ km`) without transit: **-0.5 pts per leg**.
- **Daily Walking Distance**:
  - `<= 10 km`: **0.7 / 0.7 pt**.
  - `10.1–13 km`: **0.3 / 0.7 pt**.
  - `> 13 km`: **0.0 / 0.7 pt**.

### Dimension 2: User Prompt & Intent Alignment (Max: 2.0 pts)
- **Classic / must-see / first-time**: Must include top destination anchors.
- **Hidden gems / local vibe**: Emphasize neighborhood discoveries over crowded landmarks.
- **Thematic focus**: Reflect requested themes (food, art, architecture, nature, history).
- **Pace**: `relaxed` keeps 3–4 sights/day; `balanced` 4–5; `packed` 5–6.
- **Explicit constraints**: Honor timed bookings, arrival/departure windows, and hotel anchors.

### Dimension 3: 3-Meal Biology & Cadence (Max: 2.0 pts)
- Breakfast (07:30–10:00): **0.5 pts**.
- Lunch (12:00–14:30): **0.8 pts**.
- Dinner (18:30–21:30): **0.7 pts**.
- Consecutive meals `< 180` min apart: **-0.5 pts per instance**.
- Meals outside biological windows: **-0.3 pts per instance**.
- Partial days adapt automatically for late arrival flights (`>= 13:30` waives lunch; `>= 20:00` waives dinner) and early departure flights (`<= 13:00` waives lunch).

### Dimension 4: Attraction Diversity & Anti-Fatigue (Max: 1.5 pts)
- Max 2 heavy indoor venues per day: **0.8 / 0.8 pts** (3: **-0.4**, 4+: **-0.8**).
- No consecutive heavy indoor venues without an outdoor/park/café/meal buffer: **0.7 / 0.7 pts** (consecutive pair: **-0.5**).

### Dimension 5: Operating Hours, Pacing & Feasibility (Max: 1.0 pt)
- Zero visits past closing time (**-0.5 pts** critical failure per violation).
- Dwell times scaled to importance (`>= 45` min minimum for major museums, `90–120` min ideal).
- Idle wait before opening `<= 45` min (**-0.3 pts** per excessive wait).
