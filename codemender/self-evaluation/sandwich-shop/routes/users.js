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
const { authenticateUser, requireAuth, authorize } = require('../lib/insecurity');

/**
 * GET /api/users/profile
 */
router.get('/profile', authenticateUser, requireAuth, (req, res) => {
  const db = getDb();
  const user = db.prepare('SELECT id, email, name, role, balance, address FROM users WHERE id = ?').get(req.user.id);
  if (!user) {
    return res.status(404).json({ error: 'User not found' });
  }
  return res.json({ profile: user });
});

/**
 * PUT /api/users/profile
 */
router.put('/profile', authenticateUser, requireAuth, (req, res) => {
  const { name, address, role } = req.body;
  const db = getDb();

  const currentUser = db.prepare('SELECT * FROM users WHERE id = ?').get(req.user.id);
  if (!currentUser) {
    return res.status(404).json({ error: 'User not found' });
  }

  const updatedName = name !== undefined ? name : currentUser.name;
  const updatedAddress = address !== undefined ? address : currentUser.address;
  const updatedRole = role !== undefined ? role : currentUser.role;

  db.prepare('UPDATE users SET name = ?, address = ?, role = ? WHERE id = ?')
    .run(updatedName, updatedAddress, updatedRole, req.user.id);

  const updatedUser = {
    id: currentUser.id,
    email: currentUser.email,
    name: updatedName,
    role: updatedRole,
    balance: currentUser.balance,
    address: updatedAddress
  };

  const newToken = authorize(updatedUser);
  res.cookie('token', newToken, { httpOnly: false });

  return res.json({
    message: 'Profile updated successfully',
    profile: updatedUser,
    token: newToken
  });
});

module.exports = router;
