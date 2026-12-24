import { defineConfig, devices } from '@playwright/test';
export default defineConfig({ testDir:'./tests/training', timeout:60000, expect:{timeout:15000}, workers:1,retries:0,
 reporter:[['list'],['html',{outputFolder:'training-report',open:'never'}]],outputDir:'training-test-results',
 use:{baseURL:'http://127.0.0.1:3430',trace:'retain-on-failure',screenshot:'only-on-failure',...(process.env.POS_TRAINING_TEST_BROWSER?{launchOptions:{executablePath:process.env.POS_TRAINING_TEST_BROWSER}}:{})},
 projects:[{name:'chromium',use:{...devices['Desktop Chrome'],viewport:{width:1600,height:1000}}}] });
