# `reels/` — We Worthit Vertical Reels

Scaffold directory for the reusable `wewortit-reels/` project inside the unified `we-worthit` monorepo.

Expected source files (copy in from your local `wewortit-reels/` folder if not yet committed — they were not present on the remote VM):
- `build_voice.py`
- `build_captions_comp.py`
- `index.html`
- `compositions/`

Generated outputs under `reels/renders/*.mp4` and `reels/renders/*.png` are ignored by the root `.gitignore`.

```bash
# From your local machine / Termux once, to add the existing source files:
cp -r ~/projects/wewortit-reels/{build_voice.py,build_captions_comp.py,index.html,compositions} ~/projects/we-worthit/reels/
```
