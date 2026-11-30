# FreshAirIQ – dehumidifier fork

Fork of [rupascha/freshairiq](https://github.com/rupascha/freshairiq) with one addition: a running
dehumidifier no longer ends up in the learned room model.

## What it changes

Upstream uses the configured room dehumidifier only for the "Use the dehumidifier" hint. The learning does
not know when it runs, so its drying is learned as the room's own behaviour. The fork tracks the device
(`dehumidifier_guard.py`) and, while it runs and for a settle time afterwards:

| Learning | Fork behaviour |
|---|---|
| Closed-room moisture per hour bucket and season | no sample while running and for 60 min after it stops |
| Household night rate | the night interval is skipped (like with learning switched off) |
| Window airing (exchange rate, IQ2, shadow forecast, outcome feedback) | the airing counts as contaminated if the dehumidifier ran during it or stopped less than 30 min before it opened |
| "Use the dehumidifier" hint | not offered while the device is already on; also offered **below** `start_rh` when the mould risk is high (surface humidity ≥ mould warning limit) and airing cannot help right now (*Do not ventilate*, *Wait*, pollen/fine-dust veto) |
| Mould warning push | names the dehumidifier while it is offered: "Lüften hilft gerade nicht – Entfeuchter einschalten." when airing cannot help, otherwise "Alternativ den Entfeuchter einschalten."; no mould warning while it is drying |

"Running" means state `on`; a `humidifier` entity that reports `action` runs only while `drying`
(`idle` = target reached). Forecasts, recommendations and already learned values are not touched.

Once a room's dehumidifier has run, its room payload carries `dehumidifier_running`,
`dehumidifier_settle_until` and `dehumidifier_learning_paused`; a skipped airing says
"Learning measurement skipped: the dehumidifier ran during or shortly before the ventilation".
Rooms without a dehumidifier behave byte-identically to upstream (coordinator golden master unchanged).

Room pushes – the mould warning included – only go out with *Notifications → scope* set to **room** or
**both**; with the default **house** scope they are published as events but not pushed.

## Installing with HACS

`hacs.json` no longer sets `zip_release`/`filename`: the fork has no release assets, so HACS installs
`custom_components/freshairiq` straight from the default branch and offers every new commit as an update.

1. Back up Home Assistant.
2. HACS: remove the original FreshAirIQ (do **not** delete the integration under Devices & services).
3. HACS → Custom repositories: add this fork as *Integration*, download, restart.

The integration keeps its domain `freshairiq`, its config entry and its learning file
(`.storage/freshairiq.learning.<entry_id>`) – nothing has to be relearned.

## Pulling in upstream releases

GitHub → *Sync fork* (or `git fetch upstream && git merge upstream/main`). Every hook is a short line
marked `# fork`; `tests/test_fork_dehumidifier_guard.py::test_hooks_are_wired` fails if a merge loses one.

## Known test differences from upstream

The upstream release gates expect `zip_release` in `hacs.json` and fail on this fork:
`tests/test_github_release_gate_025037.py`, `tests/test_marketplace_release_026700.py`.
Keep GitHub Actions disabled on the fork (their release and quality workflows are made for upstream).
