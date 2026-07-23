# Golem

Golem turns a **picture into a 3D model** on your own computer. Drop in a photo or a
drawing, wait about a minute, and you get a model you can spin around, download, and
use in a game.

Everything runs offline on your own machine. Nothing is uploaded, nothing is paid for,
and no account is needed.

> **Work in progress:** Golem works and is used daily, but it is still being built.
> Some things are rough and features will change. Anyone is welcome to try it and
> [report a problem](https://github.com/T0M13/golem/issues).

![A generated character spinning](docs/media/turntable-character.gif)
![A generated banana spinning](docs/media/turntable-banana.gif)

*Both of these were made from a single picture, by Golem, on a home PC.*

## What can you do today?

- Turn any picture of an object into a 3D model.
- Keep the **colours from the picture**, painted onto the model automatically.
- Choose how detailed the model is, from tiny **low poly** up to high detail.
- Turn a picture of a character into a model **with a skeleton**, so it can be animated.
- Spin the result around in your browser before downloading it.
- Get a **Mixamo-ready** file so you can add walking, running and dancing animations
  for free.
- Use the models in Unity, Godot, Blender, or anything else that opens `.glb` or `.fbx`.

## What you need

- A **Windows PC** with an **NVIDIA graphics card** (8 GB or more is comfortable).
- About **20 GB of free disk space**.
- [Python](https://www.python.org/downloads/) (tick *Add Python to PATH* while
  installing) and [Git](https://git-scm.com/downloads).

Golem also runs without an NVIDIA card, but it will be very slow.

## Getting started

**1. Download Golem**

```bash
git clone https://github.com/T0M13/golem.git
```

Or click the green **Code** button on GitHub, choose *Download ZIP*, and unzip it.

**2. Install it**

Double-click **`Setup Golem.cmd`**.

It installs everything by itself and tells you what it is doing. The first run
downloads several gigabytes and takes roughly 20–40 minutes depending on your
internet speed. You only do this once. If it stops halfway, run it again — it
carries on where it left off.

**3. Use it**

Double-click **`Start Golem.cmd`**. Your browser opens by itself.

When you are finished, close the browser tab. Golem notices and shuts itself down, so
nothing keeps running in the background. There is also a **`Stop Golem.cmd`** if you
want to stop it straight away.

## How to make a model

1. **Drag a picture** into the box on the left.
2. Choose **Prop** for an object, or **Character** for someone you want to animate.
3. Leave **Match colours from the image** ticked so the model keeps its colours.
4. Press **Generate**.
5. Spin the model around, then press a **Download** button.

A model takes about 20 seconds to 2 minutes, depending on your settings.

<!-- Screenshots go here once taken:
![The Golem window](docs/media/screenshot-app.png)
![A finished model in the preview](docs/media/screenshot-result.png)
-->

### Which picture works best?

- **One single object**, in the middle of the picture.
- A **plain background** (Golem removes it, but a simple one helps).
- The **whole thing visible** — for a character, head to feet.
- For characters, arms slightly away from the body works best.

### How big should the model be?

| Setting | Good for | Rough size |
| --- | --- | --- |
| Low poly | background objects, mobile games | ~200 KB |
| Game asset *(default)* | most things | ~800 KB |
| Detailed / Max | close-ups, hero objects | 3–9 MB |

Simple objects look fine with a small texture. Save the big textures for faces and
detailed props.

## Animating a character (free, with Mixamo)

[Mixamo](https://www.mixamo.com) is a free Adobe website full of ready-made
animations. Golem gives you a file made especially for it.

1. Make a **Character** with colours turned on.
2. Download the **Mixamo-ready ZIP**.
3. Upload that zip to Mixamo, follow its short guide to place the markers, and press
   *Auto-Rig*.
4. Pick any animation, download it, and drop the result into your game.

Use the Mixamo zip rather than the FBX for this. Mixamo builds its own skeleton and
does a better job when it starts from a model that has none.

If you would rather not use Mixamo, the **Textured + rigged FBX** download already
contains a skeleton and works directly in Unity.

## Frequently asked

**Does this send my pictures anywhere?**
No. Everything happens on your computer. Golem only uses the internet the first time,
to download the software and the model files.

**Is it free?**
Yes, and so is everything it installs.

**My computer got slow.**
Run **`Stop Golem.cmd`**. The 3D engine uses several gigabytes of memory while it is
open. Golem only ever runs one copy of itself, and shuts down when you close the tab.

**The preview is empty, or something looks broken.**
Close the tab, run `Stop Golem.cmd`, then start it again. If it keeps happening,
please [open an issue](https://github.com/T0M13/golem/issues) and say what you did.

**Can I sell what I make?**
The models you make are yours, but the AI models underneath have their own licences —
some restrict commercial use. Please read [NOTICE.md](NOTICE.md) before selling
anything you generate.

## For tinkerers

Golem itself is small: a Python standard-library web server plus plain HTML, CSS and
JavaScript. No frameworks, no build step.

```
app/         the web app (server.py, workflows.py, static/)
docs/media/  images used by this page
vendor/      the 3D engine, if setup installed its own copy
```

Useful settings, if you want them:

| Variable | Default | What it does |
| --- | --- | --- |
| `GOLEM_PORT` | `7861` | which address the app opens on |
| `GOLEM_IDLE_TIMEOUT` | `180` | seconds without a browser before it quits (`0` = never) |
| `GOLEM_COMFY_PATH` | auto | use a 3D engine you already have |

## Built on

Golem is a friendly front end for some excellent open-source work:

- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) — the engine everything runs on
- [Hunyuan3D](https://github.com/Tencent-Hunyuan/Hunyuan3D-2) by Tencent — picture to
  3D shape and colour
- [ComfyUI-Hunyuan3DWrapper](https://github.com/kijai/ComfyUI-Hunyuan3DWrapper) by kijai
- [ComfyUI-UniRig](https://github.com/PozzettiAndrea/ComfyUI-UniRig), wrapping
  [UniRig](https://github.com/VAST-AI-Research/UniRig) and
  [Make-It-Animatable](https://github.com/jasongzy/Make-It-Animatable) — the skeletons
- [three.js](https://threejs.org) — the 3D preview

Thank you to everyone who made those.
