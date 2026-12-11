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
const path = require('path');
const fs = require('fs');

const backupsDir = path.join(__dirname, '..', 'backups');

/**
 * GET /backups/
 * List backup files
 */
router.get('/', (req, res) => {
  if (!fs.existsSync(backupsDir)) {
    return res.status(404).json({ error: 'No backups found' });
  }

  const files = fs.readdirSync(backupsDir);
  const fileList = files.map(f => {
    const stats = fs.statSync(path.join(backupsDir, f));
    return {
      filename: f,
      size: stats.size,
      updatedAt: stats.mtime
    };
  });

  return res.json({
    message: 'Index of /backups',
    files: fileList
  });
});

/**
 * GET /backups/:file
 */
router.get('/:file', (req, res) => {
  const filename = req.params.file;
  const resolvedBackupsDir = path.resolve(backupsDir);
  const filePath = path.resolve(backupsDir, filename);

  if (
    !filename ||
    filename !== path.basename(filename) ||
    filename.includes('..') ||
    !filePath.startsWith(resolvedBackupsDir + path.sep)
  ) {
    return res.status(403).json({ error: 'Access denied' });
  }

  if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
    return res.status(404).json({ error: `File ${filename} not found` });
  }

  return res.sendFile(filePath);
});

module.exports = router;
