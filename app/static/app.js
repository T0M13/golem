/* Forge3D front-end: upload -> generate -> poll -> preview -> download */
(function () {
  "use strict";

  var state = { imageData: null, seg: "prop", polling: null };

  // ---- elements
  var $ = function (id) { return document.getElementById(id); };
  var drop = $("drop"), fileInput = $("file"), thumb = $("thumb"), dropEmpty = $("dropEmpty");
  var go = $("go"), goLabel = $("goLabel"), hint = $("hint");
  var detailSel = $("detail"), seedInput = $("seed"), noFingers = $("noFingers"), fingersWrap = $("fingersWrap");
  var colors = $("colors"), colorsWrap = $("colorsWrap");
  var polySel = $("poly"), textureSel = $("texture"), texField = $("texField"), sizeHint = $("sizeHint");
  var overlayIdle = $("overlayIdle"), overlayBusy = $("overlayBusy"), overlayError = $("overlayError");
  var busyText = $("busyText"), busySub = $("busySub"), errText = $("errText");
  var footMeta = $("footMeta"), downloads = $("downloads");
  var enginePill = $("enginePill"), engineText = $("engineText");

  // ---------------------------------------------------------------- status
  function refreshStatus() {
    fetch("/api/status").then(function (r) { return r.json(); }).then(function (s) {
      if (s.comfy_up) {
        enginePill.className = "engine-pill ready";
        engineText.textContent = s.gpu ? ("ComfyUI · " + s.gpu) : "ComfyUI ready";
      } else {
        enginePill.className = "engine-pill offline";
        engineText.textContent = "ComfyUI starts on first run";
      }
      if (!s.shape_model) {
        enginePill.className = "engine-pill offline";
        engineText.textContent = "3D model file missing";
      }
    }).catch(function () {
      enginePill.className = "engine-pill offline";
      engineText.textContent = "app offline";
    });
  }

  // ---------------------------------------------------------------- image input
  function loadFile(file) {
    if (!file || !/^image\//.test(file.type)) return;
    var reader = new FileReader();
    reader.onload = function () {
      state.imageData = reader.result;
      thumb.src = reader.result;
      thumb.classList.remove("hidden");
      dropEmpty.classList.add("hidden");
      go.disabled = false;
      hint.textContent = "Ready. Click generate.";
    };
    reader.readAsDataURL(file);
  }
  fileInput.addEventListener("change", function (e) { loadFile(e.target.files[0]); });
  ["dragenter", "dragover"].forEach(function (ev) {
    drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add("drag"); });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove("drag"); });
  });
  drop.addEventListener("drop", function (e) {
    if (e.dataTransfer.files && e.dataTransfer.files[0]) loadFile(e.dataTransfer.files[0]);
  });

  // ---------------------------------------------------------------- mode toggle
  function resolveMode() {
    if (state.seg === "rigged") return colors.checked ? "rigged_textured" : "rigged";
    return colors.checked ? "textured" : "mesh";
  }
  // rough size estimate, so the budget is understandable before generating
  var TRIS = { lowpoly: 1500, game: 8000, detailed: 25000, max: 50000 };
  var TEXMB = { "512": 0.18, "1024": 0.64, "2048": 2.49 };
  function updateSizeHint() {
    var geoMB = (TRIS[polySel.value] || 8000) * 0.000028;   // ~28 bytes per triangle
    var est = geoMB + (colors.checked ? (TEXMB[textureSel.value] || 0.64) : 0);
    sizeHint.textContent = "Estimated size ~" +
      (est < 1 ? Math.round(est * 1000) + " KB" : est.toFixed(1) + " MB");
  }

  function syncControls() {
    var rigged = state.seg === "rigged";
    fingersWrap.classList.toggle("hidden", !rigged);
    colorsWrap.classList.remove("hidden");          // colours now work for characters too
    texField.classList.toggle("hidden", !colors.checked);
    goLabel.textContent = rigged
      ? (colors.checked ? "Generate textured + rigged" : "Generate rigged model")
      : "Generate 3D model";
    updateSizeHint();
  }
  polySel.addEventListener("change", updateSizeHint);
  textureSel.addEventListener("change", updateSizeHint);
  Array.prototype.forEach.call(document.querySelectorAll(".seg-btn"), function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll(".seg-btn").forEach(function (b) { b.classList.remove("active"); });
      btn.classList.add("active");
      state.seg = btn.dataset.mode;
      syncControls();
    });
  });
  colors.addEventListener("change", function () {
    colorsWrap.classList.toggle("on", colors.checked);
    syncControls();
  });

  // ---------------------------------------------------------------- generate
  go.addEventListener("click", function () {
    if (!state.imageData) return;
    setBusy("Uploading image…", "");
    go.disabled = true;
    clearResult();
    var mode = resolveMode();
    state.activeMode = mode;
    fetch("/api/generate", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        image_data: state.imageData,
        mode: mode,
        detail: detailSel.value,
        poly: polySel.value,
        texture: textureSel.value,
        seed: parseInt(seedInput.value || "42", 10),
        no_fingers: noFingers.checked
      })
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) { return setError(res.j.error || "could not start"); }
        pollJob(res.j.job_id);
      }).catch(function () { setError("network error"); });
  });

  function pollJob(jobId) {
    var started = Date.now();
    if (state.polling) clearInterval(state.polling);
    state.polling = setInterval(function () {
      fetch("/api/jobs/" + jobId).then(function (r) { return r.json(); }).then(function (j) {
        var secs = Math.round((Date.now() - started) / 1000);
        if (j.status === "queued") {
          setBusy("Queued…", secs + "s");
        } else if (j.status === "running") {
          var what = { rigged: "Sculpting mesh, then rigging…",
                       textured: "Sculpting mesh, then painting colors…",
                       rigged_textured: "Sculpting, painting colors, then rigging…"
                     }[state.activeMode] || "Sculpting mesh…";
          setBusy(what, secs + "s elapsed");
        } else if (j.status === "done") {
          clearInterval(state.polling); state.polling = null;
          go.disabled = false;
          finish(j);
        } else if (j.status === "error") {
          clearInterval(state.polling); state.polling = null;
          go.disabled = false;
          setError(j.error || "generation failed");
        }
      }).catch(function () { /* keep polling */ });
    }, 1500);
  }

  function finish(j) {
    hideOverlays();
    var kind = { rigged: "Rigged model", textured: "Textured mesh", mesh: "Mesh",
                 rigged_textured: "Textured + rigged" }[j.mode] || "Mesh";
    var s = j.stats || {};
    var parts = [kind];
    if (s.triangles) parts.push(s.triangles.toLocaleString() + " tris");
    if (s.texture) parts.push(s.texture);
    if (s.size_mb) parts.push(s.size_mb < 1 ? Math.round(s.size_mb * 1000) + " KB" : s.size_mb + " MB");
    if (j.elapsed) parts.push(j.elapsed + "s");
    footMeta.textContent = parts.join(" · ");
    downloads.innerHTML = "";
    (j.downloads || []).forEach(function (d) {
      var a = document.createElement("a");
      a.className = "dl"; a.href = d.url; a.setAttribute("download", "");
      a.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0 4-4m-4 4-4-4"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/></svg>'
        + "<span>" + d.label + "</span>";
      downloads.appendChild(a);
    });
    if (j.preview_url) loadModel(j.preview_url, j.mode);
    else overlayIdle.classList.remove("hidden");
  }

  // ---------------------------------------------------------------- overlays
  function hideOverlays() { overlayIdle.classList.add("hidden"); overlayBusy.classList.add("hidden"); overlayError.classList.add("hidden"); }
  function setBusy(t, s) { hideOverlays(); overlayBusy.classList.remove("hidden"); busyText.textContent = t; busySub.textContent = s || ""; }
  function setError(msg) { hideOverlays(); overlayError.classList.remove("hidden"); errText.textContent = msg; go.disabled = false; }
  function clearResult() { footMeta.textContent = ""; downloads.innerHTML = ""; clearScene(); }

  // ---------------------------------------------------------------- three.js viewer
  var THREE = window.THREE, renderer, scene, camera, controls, current, raf, grid;
  var skelHelper = null, jointDots = null, showSkeleton = false;
  var skelBtn = $("skelBtn");
  function initViewer() {
    var host = document.getElementById("viewer");
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(host.clientWidth, host.clientHeight);
    if (renderer.outputEncoding !== undefined) renderer.outputEncoding = THREE.sRGBEncoding;
    host.appendChild(renderer.domElement);

    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(45, host.clientWidth / host.clientHeight, 0.01, 100);
    camera.position.set(0, 0.6, 2.6);

    controls = new THREE.OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true; controls.dampingFactor = 0.08;
    controls.autoRotate = true; controls.autoRotateSpeed = 1.2;
    // models are normalised to ~2 units, so clamp the orbit distance -
    // without this you can zoom past the camera's far plane and see nothing
    controls.minDistance = 0.6;
    controls.maxDistance = 18;

    scene.add(new THREE.HemisphereLight(0xffffff, 0x28262b, 1.15));
    var key = new THREE.DirectionalLight(0xfff2d8, 1.5); key.position.set(2, 3, 2); scene.add(key);
    var rim = new THREE.DirectionalLight(0x88aaff, 0.5); rim.position.set(-2, 1, -2); scene.add(rim);
    var fill = new THREE.DirectionalLight(0xffffff, 0.35); fill.position.set(0, -2, 3); scene.add(fill);
    grid = new THREE.GridHelper(6, 24, 0x333338, 0x1e1e22); grid.position.y = -1.02; scene.add(grid);

    window.addEventListener("resize", onResize);
    (function animate() { raf = requestAnimationFrame(animate); controls.update(); renderer.render(scene, camera); })();
  }
  function onResize() {
    var host = document.getElementById("viewer");
    if (!renderer) return;
    camera.aspect = host.clientWidth / host.clientHeight; camera.updateProjectionMatrix();
    renderer.setSize(host.clientWidth, host.clientHeight);
  }
  function clearScene() {
    if (current) { scene.remove(current); current = null; }
    if (skelHelper) { scene.remove(skelHelper); skelHelper = null; }
    if (jointDots) { scene.remove(jointDots); jointDots = null; }
    if (skelBtn) skelBtn.classList.add("hidden");
  }

  // Build a visual rig: bone lines + a dot on every joint (hands, feet, spine...)
  function buildSkeletonView(root) {
    var skinned = null;
    root.traverse(function (o) { if (!skinned && o.isSkinnedMesh) skinned = o; });
    if (!skinned || !skinned.skeleton || !skinned.skeleton.bones.length) return false;

    skelHelper = new THREE.SkeletonHelper(root);
    if (skelHelper.material) {
      skelHelper.material.linewidth = 2;
      skelHelper.material.depthTest = false;
      skelHelper.material.transparent = true;
      skelHelper.material.opacity = 0.95;
    }
    skelHelper.visible = showSkeleton;
    scene.add(skelHelper);

    var bones = skinned.skeleton.bones;
    var pts = new Float32Array(bones.length * 3);
    var v = new THREE.Vector3();
    for (var i = 0; i < bones.length; i++) {
      bones[i].updateWorldMatrix(true, false);
      v.setFromMatrixPosition(bones[i].matrixWorld);
      pts[i * 3] = v.x; pts[i * 3 + 1] = v.y; pts[i * 3 + 2] = v.z;
    }
    var geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(pts, 3));
    jointDots = new THREE.Points(geo, new THREE.PointsMaterial({
      color: 0xffcf33, size: 0.06, sizeAttenuation: true,
      depthTest: false, transparent: true
    }));
    jointDots.visible = showSkeleton;
    scene.add(jointDots);

    if (skelBtn) {
      skelBtn.classList.remove("hidden");
      skelBtn.title = bones.length + " bones - click to show/hide";
    }
    return true;
  }

  if (skelBtn) {
    skelBtn.addEventListener("click", function () {
      showSkeleton = !showSkeleton;
      skelBtn.classList.toggle("active", showSkeleton);
      if (skelHelper) skelHelper.visible = showSkeleton;
      if (jointDots) jointDots.visible = showSkeleton;
      if (current) {
        current.traverse(function (o) {
          if (o.isMesh || o.isSkinnedMesh) {
            if (showSkeleton) {
              if (o.material && !o._origOpacity) {
                o._origOpacity = o.material.opacity;
                o.material.transparent = true;
                o.material.opacity = 0.35;
              }
            } else if (o.material && o._origOpacity !== undefined) {
              o.material.opacity = o._origOpacity;
              o.material.transparent = o._origOpacity < 1;
              delete o._origOpacity;
            }
          }
        });
      }
    });
  }
  // Box3.setFromObject is unreliable for skinned/rigged meshes (it uses the
  // bind pose and any armature scaling), so measure the real vertices instead.
  function measure(obj) {
    var box = new THREE.Box3();
    var v = new THREE.Vector3();
    var found = false;
    obj.updateWorldMatrix(true, true);
    obj.traverse(function (o) {
      var geo = o.geometry;
      if (!geo || !geo.attributes || !geo.attributes.position) return;
      var pos = geo.attributes.position;
      for (var i = 0; i < pos.count; i++) {
        v.fromBufferAttribute(pos, i).applyMatrix4(o.matrixWorld);
        box.expandByPoint(v);
        found = true;
      }
    });
    return found ? box : null;
  }

  function loadModel(url, mode) {
    clearScene();
    var loader = new THREE.GLTFLoader();
    loader.load(url + "?t=" + Date.now(), function (gltf) {
      var obj = gltf.scene;
      // The rigger exports through Blender, which is Z-up; glTF viewers are
      // Y-up, so rigged models arrive lying on their back. Stand them up.
      if (mode === "rigged" || mode === "rigged_textured") {
        obj.rotation.x = -Math.PI / 2;
        obj.updateMatrixWorld(true);
      }
      var box = measure(obj) || new THREE.Box3().setFromObject(obj);
      var size = box.getSize(new THREE.Vector3());
      var center = box.getCenter(new THREE.Vector3());
      var maxDim = Math.max(size.x, size.y, size.z);
      if (!isFinite(maxDim) || maxDim <= 0) maxDim = 1;

      // normalise every model to ~2 units tall, centred on the origin
      var s = 2.0 / maxDim;
      var wrap = new THREE.Group();
      obj.scale.setScalar(s);
      obj.position.set(-center.x * s, -center.y * s, -center.z * s);
      wrap.add(obj);
      current = wrap; scene.add(wrap);

      // sit the grid just under the model
      var half = (size.y * s) / 2;
      grid.position.y = -half - 0.02;

      // frame it: pull the camera back far enough for the whole bounding sphere
      var fov = camera.fov * Math.PI / 180;
      var dist = (Math.max(size.x, size.y, size.z) * s * 0.5) / Math.tan(fov / 2) * 1.5;
      camera.position.set(0, half * 0.35, dist);
      camera.near = dist / 100;
      camera.far = dist * 100;
      camera.updateProjectionMatrix();
      controls.minDistance = dist * 0.25;
      controls.maxDistance = dist * 6;
      controls.target.set(0, 0, 0);
      controls.update();
      try { buildSkeletonView(wrap); } catch (e) { console.error("skeleton view:", e); }
      hideOverlays();
    }, undefined, function () { setError("could not load the 3D preview"); });
  }

  // ---- boot (each step isolated: a viewer failure must not kill the UI)
  try { initViewer(); } catch (e) {
    console.error("viewer init failed:", e);
    setError("3D preview unavailable: " + e.message);
  }
  try { syncControls(); } catch (e) { console.error(e); }
  refreshStatus();
  setInterval(refreshStatus, 15000);

  // Tell the server this tab is alive. When you close it, Golem shuts itself
  // down (and the ComfyUI it started) so nothing keeps eating RAM and VRAM.
  function ping() { fetch("/api/ping").catch(function () {}); }
  ping();
  setInterval(ping, 20000);
  window.addEventListener("pagehide", function () {
    try {
      if (navigator.sendBeacon) navigator.sendBeacon("/api/closing", "");
      else fetch("/api/closing", { method: "POST", keepalive: true });
    } catch (e) { /* closing anyway */ }
  });
})();
