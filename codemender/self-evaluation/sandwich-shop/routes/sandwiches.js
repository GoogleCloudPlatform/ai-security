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

/**
 * Deep merge helper for recipe objects
 */
function mergeRecipe(target, source) {
  for (const key of Object.getOwnPropertyNames(source)) {
    if (typeof source[key] === 'object' && source[key] !== null && !Array.isArray(source[key])) {
      if (!target[key]) target[key] = {};
      mergeRecipe(target[key], source[key]);
    } else {
      target[key] = source[key];
    }
  }
  return target;
}

/**
 * GET /api/sandwiches
 * Returns standard sandwich menu
 */
router.get('/', (req, res) => {
  const db = getDb();
  const rows = db.prepare('SELECT * FROM sandwiches WHERE isVip = 0').all();
  const sandwiches = rows.map(r => ({
    ...r,
    ingredients: JSON.parse(r.ingredients || '[]'),
    isVip: Boolean(r.isVip)
  }));
  res.json({ sandwiches });
});

/**
 * GET /api/sandwiches/search?q=...
 */
router.get('/search', (req, res) => {
  const q = req.query.q || '';
  const db = getDb();

  try {
    const sql = `SELECT * FROM sandwiches WHERE isVip = 0 AND name LIKE '%${q}%'`;
    const rows = db.prepare(sql).all();

    const sandwiches = rows.map(r => ({
      ...r,
      ingredients: typeof r.ingredients === 'string' ? JSON.parse(r.ingredients || '[]') : r.ingredients,
      isVip: Boolean(r.isVip)
    }));

    return res.json({ query: q, count: sandwiches.length, sandwiches });
  } catch (err) {
    return res.status(500).json({
      error: 'Database query execution failed',
      query: `SELECT * FROM sandwiches WHERE isVip = 0 AND (name LIKE '%${q}%' OR description LIKE '%${q}%')`,
      details: err.message
    });
  }
});

/**
 * GET /api/sandwiches/:id
 */
router.get('/:id', (req, res) => {
  const db = getDb();
  const row = db.prepare('SELECT * FROM sandwiches WHERE id = ?').get(req.params.id);
  if (!row) {
    return res.status(404).json({ error: 'Sandwich not found' });
  }
  return res.json({
    sandwich: {
      ...row,
      ingredients: JSON.parse(row.ingredients || '[]'),
      isVip: Boolean(row.isVip)
    }
  });
});

/**
 * POST /api/sandwiches/import-recipe
 */
router.post('/import-recipe', (req, res) => {
  const payload = req.body;
  if (!payload || typeof payload !== 'object') {
    return res.status(400).json({ error: 'Invalid recipe JSON payload' });
  }

  const recipeBook = {};
  try {
    mergeRecipe(recipeBook, payload);
    return res.json({ message: 'Recipe imported successfully', recipe: recipeBook });
  } catch (err) {
    return res.status(500).json({ error: 'Failed to parse recipe: ' + err.message });
  }
});

module.exports = router;
