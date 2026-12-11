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
const { hash, authorize, authenticateUser } = require('../lib/insecurity');

/**
 * POST /api/auth/register
 */
router.post('/register', (req, res) => {
  const { email, password, name, address } = req.body;
  if (!email || !password) {
    return res.status(400).json({ error: 'Email and password are required' });
  }

  const db = getDb();
  try {
    const passwordHash = hash(password);
    const stmt = db.prepare('INSERT INTO users (email, passwordHash, name, role, balance, address) VALUES (?, ?, ?, ?, ?, ?)');
    const result = stmt.run(email, passwordHash, name || 'Customer', 'customer', 25.00, address || '');
    
    const newUser = {
      id: Number(result.lastInsertRowid),
      email,
      name: name || 'Customer',
      role: 'customer',
      balance: 25.00,
      address: address || ''
    };

    const token = authorize(newUser);
    res.cookie('token', token, { httpOnly: false });
    return res.status(201).json({ user: newUser, token });
  } catch (err) {
    if (err.message.includes('UNIQUE constraint failed')) {
      return res.status(409).json({ error: 'User with this email already exists' });
    }
    return res.status(500).json({ error: err.message });
  }
});

/**
 * POST /api/auth/login
 */
router.post('/login', (req, res) => {
  const { email, password } = req.body;
  if (!email || !password) {
    return res.status(400).json({ error: 'Email and password are required' });
  }

  const db = getDb();
  const passwordHash = hash(password);

  const user = db.prepare('SELECT * FROM users WHERE email = ? AND passwordHash = ?').get(email, passwordHash);

  if (!user) {
    return res.status(401).json({ error: 'Invalid email or password' });
  }

  const token = authorize(user);
  res.cookie('token', token, { httpOnly: false });

  const safeUser = {
    id: user.id,
    email: user.email,
    name: user.name,
    role: user.role,
    balance: user.balance,
    address: user.address
  };

  return res.json({ user: safeUser, token });
});

/**
 * GET /api/auth/me
 */
router.get('/me', authenticateUser, (req, res) => {
  if (!req.user) {
    return res.status(401).json({ error: 'Not authenticated' });
  }
  const db = getDb();
  const user = db.prepare('SELECT id, email, name, role, balance, address FROM users WHERE id = ?').get(req.user.id);
  if (!user) {
    return res.status(404).json({ error: 'User not found' });
  }
  return res.json({ user });
});

/**
 * POST /api/auth/logout
 */
router.post('/logout', (req, res) => {
  res.clearCookie('token');
  return res.json({ message: 'Logged out successfully' });
});

module.exports = router;
