# Golem setup - installs everything needed to turn pictures into 3D models.
# Safe to run again: anything already installed is skipped.
#
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1
#
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$ROOT      = $PSScriptRoot
$VENDOR    = Join-Path $ROOT "vendor"
$STEP      = 0
$TOTAL     = 8

function Step($msg) {
    $script:STEP++
    Write-Host ""
    Write-Host "[$script:STEP/$TOTAL] $msg" -ForegroundColor Cyan
}
function Ok($msg)   { Write-Host "      $msg" -ForegroundColor Green }
function Info($msg) { Write-Host "      $msg" -ForegroundColor DarkGray }
function Fail($msg) { Write-Host ""; Write-Host "  $msg" -ForegroundColor Red; Read-Host "Press Enter to exit"; exit 1 }

Write-Host ""
Write-Host "  Golem setup" -ForegroundColor Yellow
Write-Host "  Turns a picture into a 3D model. This installs everything it needs." -ForegroundColor DarkGray
Write-Host "  First run downloads several GB and can take 20-40 minutes." -ForegroundColor DarkGray

# ---------------------------------------------------------------- 1. checks
Step "Checking your computer"

$py = $null
foreach ($c in @("python", "py")) {
    try {
        $v = & $c --version 2>&1
        if ($v -match "Python 3\.(\d+)") {
            if ([int]$Matches[1] -ge 10) { $py = (Get-Command $c).Source; break }
        }
    } catch { }
}
if (-not $py) { Fail "Python 3.10 or newer is required. Install it from https://python.org (tick 'Add to PATH')." }
Ok "Python found: $py"

try { git --version | Out-Null; Ok "Git found" }
catch { Fail "Git is required. Install it from https://git-scm.com" }

$gpu = $null
try { $gpu = (nvidia-smi --query-gpu=name,memory.total --format=csv,noheader) 2>$null } catch { }
if ($gpu) { Ok "Graphics card: $gpu" }
else { Info "No NVIDIA GPU detected - Golem will run, but very slowly." }

$freeGB = [math]::Round((Get-PSDrive -Name (Split-Path $ROOT -Qualifier).TrimEnd(':')).Free / 1GB, 1)
Info "Free disk space: $freeGB GB (about 20 GB recommended)"
if ($freeGB -lt 12) { Fail "Not enough free disk space (need ~20 GB)." }

# ---------------------------------------------------------------- 2. ComfyUI
Step "Setting up the 3D engine (ComfyUI)"

$comfy = $env:GOLEM_COMFY_PATH
if (-not $comfy) {
    foreach ($c in @((Join-Path $VENDOR "ComfyUI"), "C:\AI\ComfyUI", (Join-Path $HOME "ComfyUI"))) {
        if (Test-Path (Join-Path $c "main.py")) { $comfy = $c; break }
    }
}
if ($comfy -and (Test-Path (Join-Path $comfy "main.py"))) {
    Ok "Using the ComfyUI already on this computer: $comfy"
} else {
    $comfy = Join-Path $VENDOR "ComfyUI"
    New-Item -ItemType Directory -Force $VENDOR | Out-Null
    Info "Downloading ComfyUI (this is the engine Golem drives)..."
    git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git $comfy
    Ok "ComfyUI installed"
}
$env:GOLEM_COMFY_PATH = $comfy

# ---------------------------------------------------------------- 3. python env
Step "Creating the Python environment"

$venvPy = Join-Path $comfy "venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    & $py -m venv (Join-Path $comfy "venv")
    Ok "Environment created"
} else { Ok "Environment already exists" }
& $venvPy -m pip install --upgrade pip --quiet

# ---------------------------------------------------------------- 4. torch
Step "Installing PyTorch (the maths engine, ~3 GB)"

$hasTorch = & $venvPy -c "
try:
    import torch; print('yes' if torch.cuda.is_available() else 'cpu')
except Exception: print('no')
" 2>$null
if ($hasTorch -eq "yes") { Ok "PyTorch with GPU support already installed" }
else {
    Info "Downloading PyTorch - this is the longest step, please be patient."
    & $venvPy -m pip install torch==2.7.0 torchvision==0.22.0 torchaudio==2.7.0 --index-url https://download.pytorch.org/whl/cu128
    $chk = & $venvPy -c "import torch; print(torch.cuda.is_available())"
    if ($chk -match "True") { Ok "PyTorch installed and your GPU is visible" }
    else { Info "PyTorch installed, but no GPU detected - it will be slow." }
}

# ---------------------------------------------------------------- 5. comfy deps
Step "Installing engine requirements"
& $venvPy -m pip install -r (Join-Path $comfy "requirements.txt") --quiet
Ok "Done"

# ---------------------------------------------------------------- 6. nodes
Step "Installing the 3D add-ons"

$nodes = Join-Path $comfy "custom_nodes"
New-Item -ItemType Directory -Force $nodes | Out-Null

function Clone-Node($name, $url) {
    $dest = Join-Path $nodes $name
    if (Test-Path (Join-Path $dest ".git")) { Info "$name already installed" }
    else { Info "Downloading $name ..."; git clone --depth 1 $url $dest }
}
Clone-Node "ComfyUI-Hunyuan3DWrapper" "https://github.com/kijai/ComfyUI-Hunyuan3DWrapper.git"
Clone-Node "ComfyUI-UniRig"           "https://github.com/PozzettiAndrea/ComfyUI-UniRig.git"
Clone-Node "ComfyUI_essentials"       "https://github.com/cubiq/ComfyUI_essentials.git"

$hy = Join-Path $nodes "ComfyUI-Hunyuan3DWrapper"
& $venvPy -m pip install -r (Join-Path $hy "requirements.txt") --quiet

# the compiled rasterizer used for texturing (prebuilt wheel ships with the node)
$wheel = Join-Path $hy "wheels\custom_rasterizer-0.1.0+torch270.cuda128-cp312-cp312-win_amd64.whl"
$hasRast = & $venvPy -c "
try:
    import custom_rasterizer; print('yes')
except Exception: print('no')
" 2>$null
if ($hasRast -ne "yes" -and (Test-Path $wheel)) { & $venvPy -m pip install $wheel --quiet; Ok "Texture renderer installed" }
elseif ($hasRast -eq "yes") { Ok "Texture renderer already installed" }
else { Info "No matching prebuilt texture renderer - texturing may be unavailable." }

# background removal, without pulling a conflicting opencv build
& $venvPy -m pip install --no-deps transparent-background timm gdown easydict pyvirtualdisplay beautifulsoup4 soupsieve PySocks "albumentations==1.3.1" qudida --quiet
Ok "Add-ons ready"

# the rigging add-on runs in its own isolated environment
Info "Preparing the rigging add-on (this can take several minutes)..."
& $venvPy -m pip install -r (Join-Path $nodes "ComfyUI-UniRig\requirements.txt") --upgrade --quiet
Push-Location (Join-Path $nodes "ComfyUI-UniRig")
try { & $venvPy install.py } catch { Info "Rigging setup reported a problem; models will still generate." }
Pop-Location

# newer ComfyUI needs this inside the isolated rigging environment too
$pixiPy = Join-Path $env:LOCALAPPDATA "Programs\comfy-env\envs\unirig-nodes\.pixi\envs\default\python.exe"
if (Test-Path $pixiPy) {
    $ck = & $venvPy -c "
try:
    import importlib.metadata as m; print(m.version('comfy-kitchen'))
except Exception: print('')
" 2>$null
    if ($ck) { & $pixiPy -m pip install "comfy-kitchen==$ck" --quiet 2>$null; Ok "Rigging add-on ready" }
}

# ---------------------------------------------------------------- 7. model
Step "Downloading the 3D model file (~5 GB)"

$models = Join-Path $comfy "models\diffusion_models"
New-Item -ItemType Directory -Force $models | Out-Null
$modelFile = Join-Path $models "hunyuan3d-dit-v2-0-fp16.safetensors"
if ((Test-Path $modelFile) -and ((Get-Item $modelFile).Length -gt 4GB)) {
    Ok "Model already downloaded"
} else {
    Info "Downloading - this takes a while on a slow connection."
    curl.exe -L --retry 3 -o $modelFile "https://huggingface.co/Kijai/Hunyuan3D-2_safetensors/resolve/main/hunyuan3d-dit-v2-0-fp16.safetensors"
    Ok "Model downloaded"
}
Info "The colour/texture models download by themselves the first time you use them."

# ---------------------------------------------------------------- 8. remember
Step "Saving your settings"
Set-Content -Path (Join-Path $ROOT "comfy-path.txt") -Value $comfy -Encoding utf8
Ok "Saved"

Write-Host ""
Write-Host "  Setup complete." -ForegroundColor Green
Write-Host "  Double-click 'Start Golem.cmd' to begin." -ForegroundColor Yellow
Write-Host ""
Read-Host "Press Enter to close"
