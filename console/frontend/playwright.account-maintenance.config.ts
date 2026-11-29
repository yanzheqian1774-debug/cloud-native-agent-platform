import {defineConfig} from '@playwright/test';
export default defineConfig({testDir:'./tests/account-maintenance',workers:1,retries:0,use:{baseURL:'http://127.0.0.1:42991',headless:true},webServer:{command:'npm run preview -- --host 127.0.0.1 --port 42991',url:'http://127.0.0.1:42991',reuseExistingServer:false},reporter:[['list']]});
