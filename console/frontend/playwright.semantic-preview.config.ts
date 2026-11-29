import {defineConfig} from '@playwright/test';
export default defineConfig({testDir:'./tests/semantic-document',testMatch:'semantic-preview.spec.ts',workers:1,retries:0,use:{baseURL:'http://127.0.0.1:42889'},webServer:{command:'./node_modules/.bin/vite --host 127.0.0.1 --port 42889 --strictPort',url:'http://127.0.0.1:42889',reuseExistingServer:false}});
