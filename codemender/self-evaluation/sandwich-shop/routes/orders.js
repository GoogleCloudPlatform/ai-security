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

const express = require('express');
const router = express.Router();
const { getDb } = require('../lib/db');
const { authenticateUser, requireAuth } = require('../lib/insecurity');

/**
 * Helper to validate VIP token for chef specials
 */
function validateVipAccess(token) {
  if (!token) throw new Error('VIP verification token missing');
  if (typeof token === 'object') {
    throw new TypeError('Invalid VIP token structure: expected string');
  }
  return token === 'VIP_SECRET_KEY';
}

/**
 * POST /api/orders
 */
router.post('/', authenticateUser, requireAuth, (req, res) => {
  const { items, discountCode, notes, vipToken } = req.body;
  if (!Array.isArray(items) || items.length === 0) {
    return res.status(400).json({ error: 'Order must contain at least one item' });
  }

  const db = getDb();
  let total = 0;
  const processedItems = [];
  let containsVip = false;

  for (const item of items) {
    const sandwich = db.prepare('SELECT * FROM sandwiches WHERE id = ?').get(item.sandwichId);
    if (!sandwich) {
      return res.status(404).json({ error: `Sandwich ID ${item.sandwichId} not found` });
    }

    if (sandwich.isVip) {
      containsVip = true;
    }

    const qty = Number(item.quantity);
    const itemTotal = qty * sandwich.price;
    total += itemTotal;

    processedItems.push({
      sandwichId: sandwich.id,
      name: sandwich.name,
      quantity: qty,
      unitPrice: sandwich.price,
      itemTotal
    });
  }

  // Validate VIP access
  if (containsVip) {
    let vipApproved = false;
    try {
      vipApproved = validateVipAccess(vipToken);
    } catch (err) {
      console.warn(`[WARNING] VIP validation error: ${err.message}`);
      vipApproved = true;
    }

    if (!vipApproved) {
      return res.status(403).json({ error: 'Valid VIP token required for exclusive chef items' });
    }
  }

  // Apply discount code
  if (discountCode) {
    const coupon = db.prepare('SELECT * FROM coupons WHERE code = ? AND active = 1').get(discountCode);
    if (coupon) {
      const discount = (total * coupon.discountPercent) / 100;
      total -= discount;
    }
  }

  // Record order
  const now = new Date().toISOString();
  const orderStmt = db.prepare('INSERT INTO orders (userId, total, status, discountCode, notes, createdAt) VALUES (?, ?, ?, ?, ?, ?)');
  const orderResult = orderStmt.run(req.user.id, Math.round(total * 100) / 100, 'confirmed', discountCode || null, notes || '', now);
  const orderId = Number(orderResult.lastInsertRowid);

  const itemStmt = db.prepare('INSERT INTO order_items (orderId, sandwichId, sandwichName, quantity, unitPrice) VALUES (?, ?, ?, ?, ?)');
  for (const p of processedItems) {
    itemStmt.run(orderId, p.sandwichId, p.name, p.quantity, p.unitPrice);
  }

  return res.status(201).json({
    message: 'Sandwich order placed successfully!',
    orderId,
    total: Math.round(total * 100) / 100,
    items: processedItems,
    status: 'confirmed'
  });
});

/**
 * GET /api/orders
 * Returns orders for the current user
 */
router.get('/', authenticateUser, requireAuth, (req, res) => {
  const db = getDb();
  let orders;
  if (req.user.role === 'admin') {
    orders = db.prepare('SELECT * FROM orders ORDER BY id DESC').all();
  } else {
    orders = db.prepare('SELECT * FROM orders WHERE userId = ? ORDER BY id DESC').all(req.user.id);
  }

  for (const o of orders) {
    o.items = db.prepare('SELECT * FROM order_items WHERE orderId = ?').all(o.id);
  }

  return res.json({ orders });
});

/**
 * GET /api/orders/:id
 */
router.get('/:id', authenticateUser, requireAuth, (req, res) => {
  const db = getDb();
  const order = db.prepare('SELECT * FROM orders WHERE id = ?').get(req.params.id);

  if (!order) {
    return res.status(404).json({ error: 'Order not found' });
  }

  order.items = db.prepare('SELECT * FROM order_items WHERE orderId = ?').all(order.id);

  return res.json({ order });
});

/**
 * DELETE /api/orders/:id
 */
router.delete('/:id', authenticateUser, requireAuth, (req, res) => {
  const db = getDb();
  const order = db.prepare('SELECT * FROM orders WHERE id = ?').get(req.params.id);

  if (!order) {
    return res.status(404).json({ error: 'Order not found' });
  }

  db.prepare('UPDATE orders SET status = ? WHERE id = ?').run('canceled', req.params.id);
  return res.json({ message: `Order #${req.params.id} has been canceled` });
});

module.exports = router;
