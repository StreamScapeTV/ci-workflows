// Loaded through NODE_OPTIONS when `npm test` runs with a report (report-common.sh). The report options are for the test
// runner alone: a `node --test` that a test starts itself would else write into the same report file and break it.
if (process.execArgv.includes('--test')) {
  const before = process.env.CI_NODE_OPTIONS_BEFORE;
  if (before) process.env.NODE_OPTIONS = before;
  else delete process.env.NODE_OPTIONS;
  delete process.env.CI_NODE_OPTIONS_BEFORE;
}
