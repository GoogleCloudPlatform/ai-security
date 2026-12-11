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

const path = require('path');
const fs = require('fs');
const express = require('express');
const cors = require('cors');
const cookieParser = require('cookie-parser');

const config = require('./config/default.json');
const { getDb } = require('./lib/db');
const { requestLogger, log, getLogContents } = require('./lib/logger');

const authRoutes = require('./routes/auth');
const sandwichRoutes = require('./routes/sandwiches');
const orderRoutes = require('./routes/orders');
const reviewRoutes = require('./routes/reviews');
const userRoutes = require('./routes/users');
const adminRoutes = require('./routes/admin');
const backupRoutes = require('./routes/backup');
const debugRoutes = require('./routes/debug');

const app = express();
const PORT = process.env.PORT || config.port || 3000;
const HOST = process.env.HOST || config.host || '0.0.0.0';

// Initialize Database & Seed data
getDb(config);

// CORS configuration
app.use(cors({
  origin: '*',
  credentials: true
}));

// Body parsers
app.use(express.json({ limit: '10mb' }));
app.use(express.urlencoded({ extended: true }));
app.use(cookieParser());

// Request logger
app.use(requestLogger);

// Static frontend assets
app.use(express.static(path.join(__dirname, 'public')));

// Mount API routes
app.use('/api/auth', authRoutes);
app.use('/api/sandwiches', sandwichRoutes);
app.use('/api/orders', orderRoutes);
app.use('/api/reviews', reviewRoutes);
app.use('/api/users', userRoutes);
app.use('/api/admin', adminRoutes);
app.use('/api/debug', debugRoutes);
app.use('/backups', backupRoutes);

// Application log endpoint
app.get('/logs/app.log', (req, res) => {
  res.setHeader('Content-Type', 'text/plain');
  res.send(getLogContents() || '# Empty log\n');
});

// Single Page Application Fallback
app.get('*', (req, res, next) => {
  if (req.path.startsWith('/api') || req.path.startsWith('/backups') || req.path.startsWith('/logs')) {
    return next();
  }
  res.sendFile(path.join(__dirname, 'public', 'index.html'));
});

// Error handling middleware
app.use((err, req, res, next) => {
  log('error', `Unhandled Exception: ${err.message}`, { stack: err.stack });

  res.status(500).json({
    error: 'Internal Server Error',
    message: err.message,
    stack: config.debugMode ? err.stack : undefined,
    request: {
      method: req.method,
      url: req.originalUrl,
      headers: req.headers,
      body: req.body
    },
    system: config.debugMode ? {
      node: process.version,
      pid: process.pid,
      cwd: process.cwd()
    } : undefined
  });
});

let server = null;
if (process.env.NODE_ENV !== 'test') {
  server = app.listen(PORT, HOST, () => {
    console.log(`
🥪 ======================================================== 🥪
                 Vulnerable Sandwich Shop
============================================================
  🌐 Server listening at: http://${HOST === '0.0.0.0' ? 'localhost' : HOST}:${PORT}
  📦 Database: SQLite (${config.dbPath})
============================================================
`);
  });
}

module.exports = { app, server };
