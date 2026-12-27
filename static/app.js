const state = {
  token: localStorage.getItem("tg_token") || "",
  profile: null,
  isSignup: false,
  firebaseAuth: null,
  voiceOut: false,
  busy: false,
  orderEventSource: null,
  pendingPreview: null,
};

const $ = (id) => document.getElementById(id);

function showScreen(name) {
  document.querySelectorAll(".screen").forEach((s) => s.classList.remove("active"));
  $(`screen-${name}`).classList.add("active");
}

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  const res = await fetch(path, { ...opts, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.message || data.detail || `Request failed (${res.status})`);
  return data;
}

async function initApp() {
  const cfg = await api("/api/config/public");
  if (cfg.firebase_enabled) {
    $("firebase-auth-box").classList.remove("hidden");
    $("demo-auth-box").classList.add("hidden");
    const { initializeApp } = await import("https://www.gstatic.com/firebasejs/11.0.1/firebase-app.js");
    const { getAuth, signInWithEmailAndPassword, createUserWithEmailAndPassword, signOut } = await import(
      "https://www.gstatic.com/firebasejs/11.0.1/firebase-auth.js"
    );
    const app = initializeApp(cfg.firebase);
    state.firebaseAuth = { auth: getAuth(app), signInWithEmailAndPassword, createUserWithEmailAndPassword, signOut };
  }

  if (state.token) {
    try {
      await loadProfileAndEnter();
      return;
    } catch {
      state.token = "";
      localStorage.removeItem("tg_token");
    }
  }
  showScreen("login");
}

function showToast(msg) {
  const el = $("toast-banner");
  el.textContent = msg;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 5000);
}

async function loadProfileAndEnter(justSignedUp = false) {
  state.profile = await api("/api/profile");
  populateProfileForm(state.profile);
  updateTopbarPill();
  await refreshCart();
  if (!state.profile.address) {
    if (justSignedUp) {
      $("signup-success-box").classList.remove("hidden");
      $("prof-msg").textContent = "Account created successfully! Please complete your delivery profile below.";
      $("prof-msg").classList.remove("hidden");
      showToast("Account created successfully! Please complete your delivery profile.");
    } else {
      $("signup-success-box").classList.add("hidden");
    }
    showScreen("profile");
  } else {
    if (justSignedUp) {
      showToast("Account created successfully!");
    }
    showScreen("dashboard");
  }
}

function updateTopbarPill() {
  const p = state.profile;
  if (!p) return;
  const al = p.allergens.length ? `No ${p.allergens.join(", ")}` : "No allergies";
  $("profile-pill").textContent = `${p.city} • ${p.diet} • ${al} • ₹${p.default_budget}`;
}

function populateProfileForm(p) {
  $("prof-email").textContent = p.email ? `Signed in as ${p.email}` : "";
  $("prof-city").value = p.city || "Bengaluru";
  $("prof-budget").value = p.default_budget || 500;
  $("prof-address").value = p.address || "";
  $("prof-coords").textContent = p.lat && p.lng ? `Coords: ${p.lat.toFixed(4)}, ${p.lng.toFixed(4)}${p.is_estimated_location ? " (City estimate)" : ""}` : "";
  document.querySelectorAll('input[name="diet"]').forEach((r) => (r.checked = r.value === p.diet));
  document.querySelectorAll('input[name="allergen"]').forEach((c) => (c.checked = (p.allergens || []).includes(c.value)));
}

// --- Auth Handlers ---
$("tab-signin").onclick = () => {
  state.isSignup = false;
  $("tab-signin").classList.add("active");
  $("tab-signup").classList.remove("active");
  $("auth-submit").textContent = "Sign in";
};
$("tab-signup").onclick = () => {
  state.isSignup = true;
  $("tab-signup").classList.add("active");
  $("tab-signin").classList.remove("active");
  $("auth-submit").textContent = "Create account";
};
$("toggle-pwd").onclick = () => {
  const inp = $("auth-password");
  inp.type = inp.type === "password" ? "text" : "password";
  $("toggle-pwd").textContent = inp.type === "password" ? "Show" : "Hide";
};

$("auth-form").onsubmit = async (e) => {
  e.preventDefault();
  $("auth-error").classList.add("hidden");
  try {
    const email = $("auth-email").value.trim();
    const pwd = $("auth-password").value;
    const fb = state.firebaseAuth;
    const cred = state.isSignup
      ? await fb.createUserWithEmailAndPassword(fb.auth, email, pwd)
      : await fb.signInWithEmailAndPassword(fb.auth, email, pwd);
    state.token = await cred.user.getIdToken();
    localStorage.setItem("tg_token", state.token);
    await loadProfileAndEnter(state.isSignup);
  } catch (err) {
    let msg = err.message || "Authentication failed.";
    if (msg.includes("email-already-in-use") || msg.includes("EMAIL_EXISTS")) {
      msg = "This email is already registered. Please sign in with your password.";
      $("tab-signin").click();
    }
    $("auth-error").textContent = msg;
    $("auth-error").classList.remove("hidden");
  }
};

$("demo-form").onsubmit = async (e) => {
  e.preventDefault();
  const res = await api("/api/auth/demo-login", {
    method: "POST",
    body: JSON.stringify({
      email: $("demo-email").value.trim(),
      city: $("demo-city").value,
      diet: "veg",
      allergens: [],
      budget: 600,
    }),
  });
  state.token = res.token;
  localStorage.setItem("tg_token", state.token);
  await loadProfileAndEnter();
};

// --- Profile Handlers ---
$("btn-locate").onclick = () => {
  if (!navigator.geolocation) return;
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      state.profile.lat = pos.coords.latitude;
      state.profile.lng = pos.coords.longitude;
      state.profile.is_estimated_location = false;
      $("prof-coords").textContent = `GPS: ${pos.coords.latitude.toFixed(4)}, ${pos.coords.longitude.toFixed(4)}`;
    },
    () => {
      $("prof-coords").textContent = "Location permission denied; enter address manually.";
    }
  );
};

$("profile-form").onsubmit = async (e) => {
  e.preventDefault();
  const diet = document.querySelector('input[name="diet"]:checked').value;
  const allergens = Array.from(document.querySelectorAll('input[name="allergen"]:checked')).map((c) => c.value);
  const body = {
    city: $("prof-city").value,
    address: $("prof-address").value.trim(),
    default_budget: parseInt($("prof-budget").value, 10),
    diet,
    allergens,
  };
  if (state.profile && !state.profile.is_estimated_location && state.profile.lat && state.profile.lng) {
    body.lat = state.profile.lat;
    body.lng = state.profile.lng;
  }
  state.profile = await api("/api/profile", { method: "PUT", body: JSON.stringify(body) });
  state.pendingPreview = null;
  renderPreviewButtons();
  updateTopbarPill();
  $("prof-msg").textContent = "Profile saved successfully!";
  $("prof-msg").classList.remove("hidden");
  showScreen("dashboard");
  showToast("Profile created & saved! Your diet, allergens, and delivery settings are active.");
};

async function doLogout() {
  if (state.firebaseAuth) await state.firebaseAuth.signOut(state.firebaseAuth.auth);
  state.token = "";
  state.profile = null;
  state.pendingPreview = null;
  if (state.orderEventSource) state.orderEventSource.close();
  localStorage.removeItem("tg_token");
  showScreen("login");
}

$("btn-profile").onclick = () => {
  populateProfileForm(state.profile);
  showScreen("profile");
};
$("btn-back-dash").onclick = () => showScreen("dashboard");
$("btn-logout").onclick = doLogout;
$("btn-prof-logout").onclick = doLogout;

$("btn-new-chat").onclick = async () => {
  await api("/api/chat/reset", { method: "POST" }).catch(() => {});
  $("chat-messages").innerHTML = `
    <div class="msg bot">
      <div class="bubble">Started a fresh chat! Tell me what you'd like to eat in English or Hinglish.</div>
    </div>`;
  state.pendingPreview = null;
  renderPreviewButtons();
  showToast("Started a new chat session.");
};

// --- Cart & Preview ---
async function refreshCart() {
  const cart = await api("/api/cart");
  renderCart(cart);
}

function renderCart(cart) {
  const hasItems = cart.items && cart.items.length > 0;
  $("cart-restaurant").textContent = cart.restaurant_name || "Cart is empty";
  $("cart-eta").textContent = cart.eta_minutes ? `ETA ~${cart.eta_minutes}m` : "";
  $("cart-total").textContent = `₹${cart.total || 0}`;
  $("btn-review-order").disabled = !hasItems;
  $("btn-clear-cart").classList.toggle("hidden", !hasItems);

  const list = $("cart-items");
  list.innerHTML = "";
  (cart.items || []).forEach((item) => {
    const row = document.createElement("div");
    row.className = "cart-item";
    row.innerHTML = `
      <div>
        <strong>${item.name}</strong>
        <div class="muted">₹${item.price} each</div>
      </div>
      <div class="qty-ctrl">
        <button type="button" data-act="dec">−</button>
        <span>${item.quantity}</span>
        <button type="button" data-act="inc">+</button>
        <button type="button" data-act="rem" title="Remove">✕</button>
      </div>
    `;
    row.querySelector('[data-act="dec"]').onclick = () => mutateCart(item.dish_id, item.quantity - 1, "set");
    row.querySelector('[data-act="inc"]').onclick = () => mutateCart(item.dish_id, item.quantity + 1, "set");
    row.querySelector('[data-act="rem"]').onclick = () => mutateCart(item.dish_id, 1, "remove");
    list.appendChild(row);
  });

  if (cart.blockers && cart.blockers.length) {
    $("cart-blockers").textContent = cart.blockers.join(" ");
    $("cart-blockers").classList.remove("hidden");
  } else {
    $("cart-blockers").classList.add("hidden");
  }
}

async function mutateCart(dish_id, quantity, action) {
  try {
    const cart = await api("/api/cart", {
      method: "POST",
      body: JSON.stringify({ dish_id, quantity, action }),
    });
    state.pendingPreview = null;
    renderPreviewButtons();
    renderCart(cart);
  } catch (err) {
    alert(err.message);
  }
}

function renderPreviewButtons() {
  if (state.pendingPreview) {
    $("cart-actions").classList.add("hidden");
    $("preview-actions").classList.remove("hidden");
    const hv = state.pendingPreview.requires_high_value_confirm ? " (High-value: 2-step confirm)" : "";
    $("preview-note").textContent = `Ready: ₹${state.pendingPreview.total}${hv}`;
    $("btn-confirm-order").textContent =
      state.pendingPreview.stage === "high_value_final"
        ? `Confirm Again ₹${state.pendingPreview.total}`
        : `Confirm ₹${state.pendingPreview.total}`;
  } else {
    $("cart-actions").classList.remove("hidden");
    $("preview-actions").classList.add("hidden");
  }
}

$("btn-review-order").onclick = async () => {
  try {
    const prev = await api("/api/orders/preview", { method: "POST" });
    state.pendingPreview = { ...prev, stage: "initial" };
    renderPreviewButtons();
    appendBotMessage(`Order preview ready at ${prev.restaurant_name}: ₹${prev.total} (ETA ~${prev.eta_minutes} mins). Click Confirm to place.`);
  } catch (err) {
    alert(err.message);
  }
};

$("btn-cancel-preview").onclick = () => {
  state.pendingPreview = null;
  renderPreviewButtons();
};

$("btn-clear-cart").onclick = async () => {
  const cart = await api("/api/cart/clear", { method: "POST" });
  state.pendingPreview = null;
  renderPreviewButtons();
  renderCart(cart);
};

$("btn-confirm-order").onclick = () => sendChat("", true, state.pendingPreview?.confirmation_id || null);

// --- Chat & Streaming SSE (G1) ---
function appendUserMessage(text) {
  const wrap = document.createElement("div");
  wrap.className = "msg user";
  wrap.innerHTML = `<div class="bubble"></div>`;
  wrap.querySelector(".bubble").textContent = text;
  $("chat-messages").appendChild(wrap);
  $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
}

function createBotMessageNode() {
  const wrap = document.createElement("div");
  wrap.className = "msg bot";
  wrap.innerHTML = `<div class="trace-list"></div><div class="bubble">...</div>`;
  $("chat-messages").appendChild(wrap);
  $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
  return {
    traceList: wrap.querySelector(".trace-list"),
    bubble: wrap.querySelector(".bubble"),
  };
}

function appendBotMessage(text) {
  const node = createBotMessageNode();
  node.bubble.textContent = text;
}

function formatToolSummary(tool, res) {
  if (!res || res.ok === false) {
    return `Blocked (${res?.error_code || "ERROR"}): ${res?.message || "failed"}`;
  }
  if (tool === "search_restaurants") return `${res.count || 0} open restaurant(s) found`;
  if (tool === "get_menu") return `${(res.dishes || []).length} safe dishes at ${res.restaurant?.name || ""}`;
  if (tool === "add_to_cart" || tool === "view_cart") return `${res.item_count || 0} item(s) · ₹${res.total || 0}`;
  if (tool === "preview_order") return `Preview ₹${res.total} · ETA ~${res.eta_minutes}m`;
  if (tool === "place_order") return res.order_id ? `Order ${res.order_id} (${res.status})` : res.status || "Updated";
  if (tool === "track_order") return `${res.order_id}: ${res.status}`;
  if (tool === "cancel_order") return `${res.order_id}: ${res.status}`;
  return "Done";
}

function setBusy(flag) {
  state.busy = flag;
  $("btn-send").disabled = flag;
  document.querySelectorAll(".chip").forEach((c) => (c.disabled = flag));
}

async function sendChat(text, confirmAction = false, confirmationId = null) {
  if (state.busy) return;
  if (!confirmAction && !text.trim()) return;
  setBusy(true);

  if (text.trim()) appendUserMessage(text);
  const botNode = createBotMessageNode();
  botNode.bubble.textContent = "Thinking...";
  let hasStreamedToken = false;

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${state.token}`,
      },
      body: JSON.stringify({ message: text, confirm_action: confirmAction, confirmation_id: confirmationId }),
    });

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.detail || errData.message || `Server error (${res.status})`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n\n");
      buf = lines.pop() || "";

      for (const chunk of lines) {
        if (!chunk.startsWith("data: ")) continue;
        const ev = JSON.parse(chunk.slice(6));
        if (ev.type === "tool_start") {
          if (!hasStreamedToken) botNode.bubble.textContent = `Running ${ev.tool}...`;
        } else if (ev.type === "tool_result") {
          const det = document.createElement("details");
          det.className = `trace-item${ev.result && ev.result.ok === false ? " err" : ""}`;
          const icon = ev.result && ev.result.ok === false ? "✕" : "✓";
          const summaryTxt = formatToolSummary(ev.tool, ev.result);
          det.innerHTML = `<summary>${icon} ${ev.tool} · ${summaryTxt} (${ev.elapsed_ms}ms)</summary><pre></pre>`;
          det.querySelector("pre").textContent = JSON.stringify(ev.result, null, 2);
          botNode.traceList.appendChild(det);
        } else if (ev.type === "cart_update") {
          state.pendingPreview = null;
          renderPreviewButtons();
          renderCart(ev.cart);
        } else if (ev.type === "preview_ready") {
          state.pendingPreview = ev.preview;
          renderPreviewButtons();
        } else if (ev.type === "preview_cleared") {
          state.pendingPreview = null;
          renderPreviewButtons();
        } else if (ev.type === "order_placed") {
          state.pendingPreview = null;
          renderPreviewButtons();
          startLiveTracking(ev.order.order_id);
        } else if (ev.type === "token") {
          if (!hasStreamedToken) {
            botNode.bubble.textContent = "";
            hasStreamedToken = true;
          }
          botNode.bubble.textContent += ev.text;
          $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
        }
      }
    }

    if (!hasStreamedToken && botNode.bubble.textContent.startsWith("Running ") || botNode.bubble.textContent === "Thinking...") {
      botNode.bubble.textContent = "No response received from server. Please check server logs or try again.";
    }
    if (state.voiceOut && botNode.bubble.textContent && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(new SpeechSynthesisUtterance(botNode.bubble.textContent));
    }
  } catch (err) {
    botNode.bubble.textContent = `Error: ${err.message}`;
  } finally {
    setBusy(false);
  }
}

$("chat-form").onsubmit = (e) => {
  e.preventDefault();
  const txt = $("chat-input").value;
  $("chat-input").value = "";
  sendChat(txt, false);
};

document.querySelectorAll(".chip").forEach((c) => {
  c.onclick = () => sendChat(c.dataset.text, false);
});

const ORDER_STAGES = [
  ["PLACED", "Placed"],
  ["ACCEPTED", "Accepted"],
  ["PREPARING", "Preparing"],
  ["OUT_FOR_DELIVERY", "On way"],
  ["DELIVERED", "Delivered"],
];

function renderOrderStages(currentStatus) {
  const bar = $("live-order-steps");
  bar.innerHTML = "";
  if (currentStatus === "CANCELLED") return;
  const idx = ORDER_STAGES.findIndex(([k]) => k === currentStatus);
  ORDER_STAGES.forEach(([, label], i) => {
    const div = document.createElement("div");
    div.className = "stage-step" + (i < idx ? " done" : i === idx ? " active" : "");
    div.textContent = label;
    bar.appendChild(div);
  });
}

// --- Live Order Tracking SSE (G3) ---
function startLiveTracking(orderId) {
  if (state.orderEventSource) state.orderEventSource.close();
  $("live-order-card").classList.remove("hidden");
  $("live-order-id").textContent = orderId;
  let lastSeen = null;

  const es = new EventSource(`/api/orders/${orderId}/events?token=${encodeURIComponent(state.token)}`);
  state.orderEventSource = es;

  es.onmessage = (e) => {
    const info = JSON.parse(e.data);
    if (!info.ok) return;
    $("live-order-status").textContent = info.status;
    renderOrderStages(info.status);
    $("live-order-meta").textContent = `${info.restaurant_name} • ₹${info.total} • ETA ~${info.eta_minutes}m`;
    $("btn-cancel-order").classList.toggle("hidden", !info.can_cancel);
    $("btn-cancel-order").onclick = async () => {
      try {
        await api(`/api/orders/${orderId}/cancel`, { method: "POST" });
      } catch (err) {
        alert(err.message);
      }
    };
    if (info.status !== lastSeen) {
      lastSeen = info.status;
      appendBotMessage(`Order ${orderId} update: ${info.status}`);
    }
    if (info.status === "DELIVERED" || info.status === "CANCELLED") {
      es.close();
    }
  };
}

// --- Orders Modal ---
$("btn-orders").onclick = async () => {
  const data = await api("/api/orders");
  const list = $("orders-list");
  list.innerHTML = data.orders.length ? "" : "<p class='muted'>No orders yet.</p>";
  data.orders.forEach((o) => {
    const div = document.createElement("div");
    div.className = "order-row";
    div.innerHTML = `
      <div class="row-between">
        <strong>${o.order_id} • ${o.restaurant_name}</strong>
        <span class="status-badge">${o.status}</span>
      </div>
      <div class="muted">₹${o.total} • ${o.items.map((i) => `${i.quantity}x ${i.name}`).join(", ")}</div>
    `;
    list.appendChild(div);
  });
  $("orders-modal").classList.remove("hidden");
};
$("btn-close-orders").onclick = () => $("orders-modal").classList.add("hidden");

// --- Browse Restaurants Modal ---
async function openRestaurantsModal() {
  $("rest-modal-title").textContent = `Open Restaurants in ${state.profile?.city || "your city"}`;
  $("rest-list").innerHTML = "<p class='muted'>Loading...</p>";
  $("rest-modal").classList.remove("hidden");
  const data = await api("/api/restaurants?limit=15");
  const list = $("rest-list");
  list.innerHTML = data.restaurants.length ? "" : "<p class='muted'>No matching open restaurants for your current diet/allergens.</p>";
  data.restaurants.forEach((r) => {
    const div = document.createElement("div");
    div.className = "order-row";
    div.innerHTML = `
      <div class="row-between">
        <strong>${r.name} (${r.id})</strong>
        <button type="button" class="btn-ghost btn-xs">View Menu</button>
      </div>
      <div class="muted">${r.cuisine} • ★ ${r.rating} • ETA ~${r.eta_minutes}m</div>
    `;
    div.querySelector("button").onclick = () => openMenuView(r.id);
    list.appendChild(div);
  });
}

async function openMenuView(restaurantId) {
  const data = await api(`/api/restaurants/${restaurantId}/menu`);
  $("rest-modal-title").textContent = `${data.restaurant.name} (${data.restaurant.id})`;
  const list = $("rest-list");
  list.innerHTML = `<button id="btn-back-rests" type="button" class="btn-ghost btn-xs">← All Restaurants</button>`;
  $("btn-back-rests").onclick = openRestaurantsModal;
  if (!data.dishes.length) {
    list.innerHTML += "<p class='muted'>No dishes match your current diet/allergens here.</p>";
    return;
  }
  data.dishes.forEach((d) => {
    const row = document.createElement("div");
    row.className = "menu-row";
    row.innerHTML = `
      <div>
        <strong>${d.name}</strong> <span class="muted">(${d.veg_type}${d.jain_friendly ? ", Jain" : ""})</span>
        <div class="muted">₹${d.price} • Spice ${d.spice_label} • ETA ~${d.eta_minutes}m</div>
      </div>
      <button type="button" class="btn-primary btn-xs">Add</button>
    `;
    row.querySelector("button").onclick = async () => {
      await mutateCart(d.id, 1, "add");
      showToast(`Added ${d.name} to cart.`);
    };
    list.appendChild(row);
  });
}

$("btn-browse-rest").onclick = openRestaurantsModal;
$("btn-close-rest").onclick = () => $("rest-modal").classList.add("hidden");

// --- Voice Bonus (Web Speech API) ---
$("btn-voice-toggle").onclick = () => {
  state.voiceOut = !state.voiceOut;
  $("btn-voice-toggle").textContent = state.voiceOut ? "🔊 Voice: On" : "🔊 Voice: Off";
};

$("btn-mic").onclick = () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    alert("Speech recognition is not supported in this browser. Please type instead.");
    return;
  }
  const rec = new SR();
  rec.lang = "en-IN";
  rec.interimResults = false;
  $("btn-mic").textContent = "🎙️...";
  rec.onresult = (ev) => {
    $("chat-input").value = ev.results[0][0].transcript;
    $("btn-mic").textContent = "🎤";
  };
  rec.onerror = () => {
    $("btn-mic").textContent = "🎤";
  };
  rec.start();
};

initApp();
