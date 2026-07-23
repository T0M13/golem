# Golem

Golem turns one picture into a 3D model on your own computer.

<table>
  <tr>
    <th>Picture</th>
    <th>3D model</th>
  </tr>
  <tr>
    <td><img src="docs/media/banana-source.png" width="320" alt="A banana"></td>
    <td><img src="docs/media/banana.gif" width="320" alt="A generated 3D banana"></td>
  </tr>
</table>

## What it does

- Makes a textured 3D model from a photo or drawing.
- Shows the model in your browser.
- Downloads models as `.glb` or `.fbx` files.
- Can add a skeleton to characters.
- Runs a persistent list of images unattended and saves every result automatically.
- Runs locally, so your pictures stay on your computer.

## What you need

- Windows
- An NVIDIA graphics card with at least 8 GB of VRAM
- About 20 GB of free space
- [Python](https://www.python.org/downloads/) and [Git](https://git-scm.com/downloads)

## Install

```bash
git clone https://github.com/T0M13/golem.git
```

Open the downloaded folder and double-click **`Setup Golem.cmd`**.

## Use

1. Double-click **`Start Golem.cmd`**.
2. Drop in a picture.
3. Choose **Prop** or **Character**.
4. Click **Generate**.
5. Preview and download the model.

## Unattended queue

Open the optional **Generation queue** panel at the bottom of the page when you
want to leave Golem working through a collection. It stays collapsed during
normal single-image use:

1. Choose the prop, texture, poly-budget, detail and seed settings.
2. Click **Add reference images** and select as many PNG/JPG/WebP files as you want.
3. Give the collection a folder name and click **Start queue**.
4. You can close the browser tab. Golem stays alive until the current queue is finished.

Jobs are processed one at a time and saved under
`data/collections/<collection>/<asset>/`. Each asset folder contains the source
image, generated model and a `metadata.json` record. The queue survives a Golem
restart, retries failures once by default, and never overwrites an older asset.

For folder-based input, copy images to `data/inbox/` and press **scan folder** in
the queue. An optional same-named `.txt` file becomes the job description:

```text
data/inbox/apple.png
data/inbox/apple.txt
```

Run **`Stop Golem.cmd`** if you want to stop Golem immediately.

Golem is still a work in progress. If something breaks, [open an issue](https://github.com/T0M13/golem/issues).
See [NOTICE.md](NOTICE.md) for third-party software and licences.
