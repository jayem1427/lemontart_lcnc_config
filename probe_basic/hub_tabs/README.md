# hub_tabs

Tabs shown inside the **MORE** tab (`probe_basic/user_tabs/shop_hub/`).

Same layout as a Probe Basic user tab: `<name>/<name>.py` with
`class UserTab(QWidget)`, plus its `.ui` / `.qss`. To move a tab in or out:

```bash
git mv probe_basic/user_tabs/<name> probe_basic/hub_tabs/<name>    # into MORE
git mv probe_basic/hub_tabs/<name> probe_basic/user_tabs/<name>    # back to its own tab
```

Button order: optional `order.txt`, one folder name per line. The rest follow
alphabetically. A hosted tab gets about 40 px less height than a top-level tab.

Docs: `docs/PROBE_BASIC_UI.md` (More tabs: the MORE hub).
