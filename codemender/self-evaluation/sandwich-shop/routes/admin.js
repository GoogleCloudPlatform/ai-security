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
const os = require('os');
const { getDb } = require('../lib/db');
const { authenticateUser, requireAdmin } = require('../lib/insecurity');

/**
 * GET /api/admin/users
 * Returns list of all users
 */
router.get('/users', authenticateUser, requireAdmin, (req, res) => {
  const db = getDb();
  const users = db.prepare('SELECT id, email, passwordHash, name, role, balance, address FROM users').all();
  res.json({ count: users.length, users });
});

/**
 * GET /api/admin/system
 * Server diagnostics and environment overview
 */
router.get('/system', authenticateUser, requireAdmin, (req, res) => {
  const db = getDb();
  const orderCount = db.prepare('SELECT COUNT(*) as count FROM orders').get().count;
  const userCount = db.prepare('SELECT COUNT(*) as count FROM users').get().count;
  const sandwichCount = db.prepare('SELECT COUNT(*) as count FROM sandwiches').get().count;

  res.json({
    system: {
      platform: os.platform(),
      release: os.release(),
      uptime: process.uptime(),
      nodeVersion: process.version,
      memoryUsage: process.memoryUsage(),
      stats: {
        totalUsers: userCount,
        totalOrders: orderCount,
        totalSandwiches: sandwichCount
      }
    }
  });
});

module.exports = router;
