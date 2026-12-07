// Explicit capture only; never runs in the normal full E2E suite.
import baseConfig from '../playwright.config.mjs';
export default {
  ...baseConfig,
  testDir: '.',
  testMatch: 'subscription_stage0_baseline.capture.mjs',
  workers: 1,
};
