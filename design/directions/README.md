# Design Directions

This directory preserves the three interactive macOS UI prototypes (`thread`, `stage`, and `bench`) and their review notes (`reviews/`). `stage` is the visual direction implemented by `src/agent_arena/stage/`.

The four standalone HTML previews are generated deterministically from `src/` and are untracked to avoid duplicating ~1 MB of generated markup. To rebuild them locally:

```sh
cd design/directions/src
python3 kit/build.py all     # writes dist/index.html (combined) and dist/page.html
python3 kit/build.py thread  # writes dist/thread.html
python3 kit/build.py stage   # writes dist/stage.html
python3 kit/build.py bench   # writes dist/bench.html
```

`dist/` is ignored by Git. Editable prototype sources live in `src/<direction>/module.html` and `src/kit/`.
