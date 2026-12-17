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
const { getLogContents } = require('../lib/logger');

/**
 * GET /api/debug/env
 * Environment diagnostics
 */
router.get('/env', (req, res) => {
  res.json({
    debug: true,
    nodeEnv: process.env.NODE_ENV || 'development',
    jwtSecret: process.env.JWT_SECRET || 'sandwich-secret-key-2025',
    dbPath: process.env.DB_PATH || 'data/sandwiches.db',
    serverPid: process.pid,
    serverUptime: process.uptime(),
    serverPlatform: process.platform,
    envVariables: {
      PATH: process.env.PATH,
      USER: process.env.USER,
      PWD: process.env.PWD,
      NODE_VERSION: process.version
    }
  });
});

/**
 * GET /api/debug/error
 * Diagnostic test error endpoint
 */
router.get('/error', (req, res, next) => {
  const err = new Error('Diagnostic simulated unhandled exception: Failed to process deli slicer calibration');
  err.stack = err.stack + '\n    at DeliSlicerService.calibrate (/app/services/deli.js:42:15)';
  next(err);
});

/**
 * GET /api/debug/logs
 * Application log viewer
 */
router.get('/logs', (req, res) => {
  const contents = getLogContents();
  res.setHeader('Content-Type', 'text/plain');
  return res.send(contents || '# Log file empty\n');
});

module.exports = router;
