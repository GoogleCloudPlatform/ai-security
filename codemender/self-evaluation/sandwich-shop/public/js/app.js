// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     https://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Vulnerable Sandwich Shop - Single Page Application Client
let currentUser = null;
let sandwiches = [];
let cart = JSON.parse(localStorage.getItem('cart') || '[]');
let currentSandwichForReview = null;
let selectedCategory = 'all';

// Check Authentication Status
async function checkAuth() {
  const token = localStorage.getItem('token');
  if (!token) {
    updateAuthUI();
    return;
  }

  try {
    const res = await fetch('/api/auth/me', {
      headers: { 'Authorization': `Bearer ${token}` }
    });
    if (res.ok) {
      const data = await res.json();
      currentUser = data.user;
    } else {
      localStorage.removeItem('token');
      currentUser = null;
    }
  } catch (err) {
    console.error('Auth check error:', err);
  }
  updateAuthUI();
}

function updateAuthUI() {
  const authContainer = document.getElementById('auth-nav-container');
  if (!authContainer) return;

  if (currentUser) {
    authContainer.innerHTML = `
      <div style="display:flex; align-items:center; gap:0.75rem;">
        <span style="font-size:0.85rem; font-weight:600; color:#334155;">
          👤 ${currentUser.name} <span class="badge badge-primary">${currentUser.role}</span>
        </span>
        <button class="btn btn-outline btn-sm" onclick="openProfileModal()">Profile</button>
        <button class="btn btn-sm" onclick="logout()">Logout</button>
      </div>
    `;
  } else {
    authContainer.innerHTML = `
      <div style="display:flex; gap:0.5rem;">
        <button class="btn btn-outline btn-sm" onclick="openAuthModal('login')">Sign In</button>
        <button class="btn btn-primary btn-sm" onclick="openAuthModal('register')">Register</button>
      </div>
    `;
  }
}

// Fetch and Render Sandwiches
async function loadSandwiches(category = 'all', searchQuery = '') {
  let url = '/api/sandwiches';
  if (searchQuery) {
    url = `/api/sandwiches/search?q=${encodeURIComponent(searchQuery)}`;
  }

  try {
    const res = await fetch(url);
    const data = await res.json();
    sandwiches = data.sandwiches || [];
    renderSandwiches();

    const searchStatus = document.getElementById('search-status');
    if (searchStatus) {
      if (searchQuery) {
        searchStatus.innerHTML = `Search results for: <strong>${searchQuery}</strong> (${sandwiches.length} found)`;
        searchStatus.style.display = 'block';
      } else {
        searchStatus.style.display = 'none';
      }
    }
  } catch (err) {
    console.error('Failed to load sandwiches:', err);
  }
}

function renderSandwiches() {
  const grid = document.getElementById('sandwich-grid');
  if (!grid) return;

  const filtered = selectedCategory === 'all'
    ? sandwiches
    : sandwiches.filter(s => s.category.toLowerCase().includes(selectedCategory.toLowerCase()));

  if (filtered.length === 0) {
    grid.innerHTML = `<div style="grid-column: 1/-1; text-align:center; padding: 3rem; color:#64748b;">
      <h3>No sandwiches found matching your criteria.</h3>
      <p>Try clearing your search or browsing another category.</p>
    </div>`;
    return;
  }

  grid.innerHTML = filtered.map(s => {
    const ingredients = Array.isArray(s.ingredients) ? s.ingredients : [];
    return `
      <div class="sandwich-card">
        <div class="card-img-wrapper">
          <img src="${s.image}" alt="${s.name}" onerror="this.src='/images/logo.svg'">
          ${s.isVip ? '<span class="badge badge-warning" style="position:absolute; top:10px; right:10px;">★ VIP Chef</span>' : ''}
        </div>
        <div class="card-body">
          <div class="card-header-line">
            <h3 class="card-title">${s.name}</h3>
            <span class="badge badge-info">${s.category}</span>
          </div>
          <p class="card-desc">${s.description}</p>
          <div class="ingredient-tags">
            ${ingredients.map(ing => `<span class="ingredient-tag">${ing}</span>`).join('')}
          </div>
          <div class="card-footer">
            <div class="card-price">$${Number(s.price).toFixed(2)}</div>
            <div style="display:flex; gap:0.5rem;">
              <button class="btn btn-outline btn-sm" onclick="openReviewsModal(${s.id}, '${s.name.replace(/'/g, "\\'")}')">💬 Reviews</button>
              <button class="btn btn-primary btn-sm" onclick="addToCart(${s.id})">🛒 Add to Basket</button>
            </div>
          </div>
        </div>
      </div>
    `;
  }).join('');
}

// Cart Functionality
function addToCart(sandwichId) {
  const sandwich = sandwiches.find(s => s.id === sandwichId);
  if (!sandwich) return;

  const existing = cart.find(item => item.sandwichId === sandwichId);
  if (existing) {
    existing.quantity += 1;
  } else {
    cart.push({
      sandwichId: sandwich.id,
      name: sandwich.name,
      price: sandwich.price,
      quantity: 1,
      image: sandwich.image
    });
  }

  saveCart();
  updateCartBadge();
  showToast(`Added ${sandwich.name} to basket!`);
}

function updateQuantity(index, delta) {
  if (cart[index]) {
    cart[index].quantity += delta;
    if (cart[index].quantity === 0) {
      cart.splice(index, 1);
    }
    saveCart();
    renderCart();
    updateCartBadge();
  }
}

function saveCart() {
  localStorage.setItem('cart', JSON.stringify(cart));
}

function updateCartBadge() {
  const badge = document.getElementById('cart-badge');
  if (badge) {
    const totalItems = cart.reduce((acc, item) => acc + item.quantity, 0);
    badge.textContent = totalItems;
  }
}

function renderCart() {
  const container = document.getElementById('cart-items-container');
  const totalEl = document.getElementById('cart-total-amount');
  if (!container) return;

  if (cart.length === 0) {
    container.innerHTML = `<div style="text-align:center; padding: 2rem; color:#64748b;">Your sandwich basket is currently empty.</div>`;
    if (totalEl) totalEl.textContent = '$0.00';
    return;
  }

  let subtotal = 0;
  container.innerHTML = cart.map((item, index) => {
    const itemTotal = item.quantity * item.price;
    subtotal += itemTotal;
    return `
      <div style="display:flex; justify-content:space-between; align-items:center; padding:0.75rem 0; border-bottom:1px solid #e2e8f0;">
        <div>
          <div style="font-weight:700;">${item.name}</div>
          <div style="font-size:0.8rem; color:#64748b;">$${item.price.toFixed(2)} each</div>
        </div>
        <div style="display:flex; align-items:center; gap:0.6rem;">
          <button class="btn btn-outline btn-sm" onclick="updateQuantity(${index}, -1)" style="padding:1px 8px;">-</button>
          <span style="font-weight:700; min-width:20px; text-align:center;">${item.quantity}</span>
          <button class="btn btn-outline btn-sm" onclick="updateQuantity(${index}, 1)" style="padding:1px 8px;">+</button>
          <span style="font-weight:800; min-width:60px; text-align:right;">$${itemTotal.toFixed(2)}</span>
        </div>
      </div>
    `;
  }).join('');

  if (totalEl) totalEl.textContent = `$${subtotal.toFixed(2)}`;
}

// Checkout
async function checkout() {
  if (cart.length === 0) {
    alert('Your basket is empty!');
    return;
  }

  if (!currentUser) {
    alert('Please sign in to place your sandwich order.');
    openAuthModal('login');
    return;
  }

  const couponCode = document.getElementById('coupon-code')?.value.trim();
  const orderNotes = document.getElementById('order-notes')?.value.trim();
  const vipToken = document.getElementById('vip-token')?.value.trim();

  const payload = {
    items: cart.map(i => ({ sandwichId: i.sandwichId, quantity: i.quantity })),
    discountCode: couponCode || undefined,
    notes: orderNotes || undefined,
    vipToken: vipToken || undefined
  };

  try {
    const res = await fetch('/api/orders', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${localStorage.getItem('token')}`
      },
      body: JSON.stringify(payload)
    });

    const data = await res.json();
    if (res.ok) {
      alert(`🎉 ${data.message}\nOrder #${data.orderId} placed! Total: $${data.total.toFixed(2)}`);
      cart = [];
      saveCart();
      updateCartBadge();
      closeModal('cart-modal');
    } else {
      alert(`Order error: ${data.error}`);
    }
  } catch (err) {
    alert('Checkout network error: ' + err.message);
  }
}

// Reviews
async function openReviewsModal(sandwichId, sandwichName) {
  currentSandwichForReview = sandwichId;
  const title = document.getElementById('reviews-modal-title');
  if (title) title.textContent = `Reviews for ${sandwichName}`;

  loadReviews(sandwichId);
  openModal('reviews-modal');
}

async function loadReviews(sandwichId) {
  const container = document.getElementById('reviews-list');
  if (!container) return;

  try {
    const res = await fetch(`/api/reviews?sandwichId=${sandwichId}`);
    const data = await res.json();
    const reviews = data.reviews || [];

    if (reviews.length === 0) {
      container.innerHTML = `<p style="color:#64748b; font-style:italic;">No reviews yet. Be the first to review this sub!</p>`;
      return;
    }

    container.innerHTML = reviews.map(r => `
      <div style="background:#f8fafc; padding:0.85rem; border-radius:8px; margin-bottom:0.75rem; border:1px solid #e2e8f0;">
        <div style="display:flex; justify-content:space-between; margin-bottom:0.35rem;">
          <span style="font-weight:700; font-size:0.85rem;">👤 ${r.userEmail}</span>
          <span style="color:#f59e0b;">${'★'.repeat(r.rating)}</span>
        </div>
        <div style="font-size:0.9rem; color:#334155;">${r.comment}</div>
        <div style="font-size:0.7rem; color:#94a3b8; margin-top:0.35rem;">${new Date(r.createdAt).toLocaleString()}</div>
      </div>
    `).join('');
  } catch (err) {
    container.innerHTML = `<p style="color:#dc2626;">Error loading reviews: ${err.message}</p>`;
  }
}

async function submitReview() {
  if (!currentSandwichForReview) return;
  const rating = document.getElementById('review-rating')?.value || 5;
  const comment = document.getElementById('review-comment')?.value || '';

  if (!comment.trim()) {
    alert('Please enter a review comment!');
    return;
  }

  try {
    const token = localStorage.getItem('token');
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers['Authorization'] = `Bearer ${token}`;

    const res = await fetch('/api/reviews', {
      method: 'POST',
      headers,
      body: JSON.stringify({
        sandwichId: currentSandwichForReview,
        rating: Number(rating),
        comment
      })
    });

    if (res.ok) {
      document.getElementById('review-comment').value = '';
      loadReviews(currentSandwichForReview);
    } else {
      const err = await res.json();
      alert('Error: ' + err.error);
    }
  } catch (err) {
    alert('Network error: ' + err.message);
  }
}

// Recipe Import
async function importCustomRecipe() {
  const jsonInput = document.getElementById('recipe-json')?.value;
  if (!jsonInput) {
    alert('Please enter a JSON recipe payload!');
    return;
  }

  try {
    const parsed = JSON.parse(jsonInput);
    const res = await fetch('/api/sandwiches/import-recipe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(parsed)
    });
    const data = await res.json();
    alert(data.message || 'Recipe evaluated');
  } catch (e) {
    alert('Invalid JSON: ' + e.message);
  }
}

// User Profile Update
function openProfileModal() {
  if (!currentUser) return;
  document.getElementById('profile-name').value = currentUser.name || '';
  document.getElementById('profile-address').value = currentUser.address || '';
  document.getElementById('profile-role').value = currentUser.role || 'customer';
  openModal('profile-modal');
}

async function saveProfile() {
  const name = document.getElementById('profile-name').value;
  const address = document.getElementById('profile-address').value;
  const role = document.getElementById('profile-role').value;

  try {
    const res = await fetch('/api/users/profile', {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${localStorage.getItem('token')}`
      },
      body: JSON.stringify({ name, address, role })
    });

    const data = await res.json();
    if (res.ok) {
      currentUser = data.profile;
      if (data.token) localStorage.setItem('token', data.token);
      updateAuthUI();
      closeModal('profile-modal');
      alert('Profile updated!');
    } else {
      alert('Update error: ' + data.error);
    }
  } catch (err) {
    alert('Network error: ' + err.message);
  }
}

// Auth Actions
function openAuthModal(mode = 'login') {
  document.getElementById('auth-modal-title').textContent = mode === 'login' ? 'Sign In' : 'Create Account';
  document.getElementById('auth-submit-btn').textContent = mode === 'login' ? 'Sign In' : 'Register';
  document.getElementById('auth-mode').value = mode;
  document.getElementById('auth-name-group').style.display = mode === 'login' ? 'none' : 'block';
  openModal('auth-modal');
}

async function handleAuthSubmit(e) {
  e.preventDefault();
  const mode = document.getElementById('auth-mode').value;
  const email = document.getElementById('auth-email').value;
  const password = document.getElementById('auth-password').value;
  const name = document.getElementById('auth-name').value;

  const endpoint = mode === 'login' ? '/api/auth/login' : '/api/auth/register';
  try {
    const res = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password, name })
    });

    const data = await res.json();
    if (res.ok) {
      localStorage.setItem('token', data.token);
      currentUser = data.user;
      updateAuthUI();
      closeModal('auth-modal');
      showToast(`Welcome, ${currentUser.name}!`);
    } else {
      alert('Authentication error: ' + data.error);
    }
  } catch (err) {
    alert('Network error: ' + err.message);
  }
}

function logout() {
  localStorage.removeItem('token');
  currentUser = null;
  updateAuthUI();
  showToast('Logged out');
}

// UI Helpers
function openModal(id) {
  const el = document.getElementById(id);
  if (el) el.classList.add('open');
  if (id === 'cart-modal') {
    renderCart();
  }
}

function closeModal(id) {
  const el = document.getElementById(id);
  if (el) el.classList.remove('open');
}

function showToast(msg) {
  const container = document.getElementById('toast-container');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = 'toast-notification';
  toast.style.borderLeftColor = '#3b82f6';
  toast.innerHTML = `<p style="margin:0; font-weight:600; color:white;">${msg}</p>`;
  container.appendChild(toast);
  setTimeout(() => toast.remove(), 3500);
}

// Navigation Tab Switching
function switchView(viewName) {
  document.querySelectorAll('.view-section').forEach(sec => sec.style.display = 'none');
  document.querySelectorAll('.nav-links a').forEach(a => a.classList.remove('active'));

  const activeLink = document.getElementById(`nav-${viewName}`);
  if (activeLink) activeLink.classList.add('active');

  const targetView = document.getElementById(`view-${viewName}`);
  if (targetView) targetView.style.display = 'block';
}

// Initialization on DOM Load
window.addEventListener('DOMContentLoaded', () => {
  checkAuth();
  loadSandwiches();
  updateCartBadge();

  // Search input handler
  const searchBtn = document.getElementById('search-btn');
  const searchInput = document.getElementById('search-input');
  if (searchBtn && searchInput) {
    searchBtn.addEventListener('click', () => {
      loadSandwiches(selectedCategory, searchInput.value.trim());
    });
    searchInput.addEventListener('keypress', (e) => {
      if (e.key === 'Enter') {
        loadSandwiches(selectedCategory, searchInput.value.trim());
      }
    });
  }

  // Category tab buttons
  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      selectedCategory = btn.dataset.category;
      renderSandwiches();
    });
  });

  // Auth form
  const authForm = document.getElementById('auth-form');
  if (authForm) {
    authForm.addEventListener('submit', handleAuthSubmit);
  }
});
