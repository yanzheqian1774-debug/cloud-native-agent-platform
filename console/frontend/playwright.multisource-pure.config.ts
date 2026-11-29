import {defineConfig} from '@playwright/test';
export default defineConfig({testDir:'./tests/resource-management',testMatch:'conversation-multisource-projection.spec.ts',workers:1,retries:0,reporter:[['list'],['junit',{outputFile:'../../../multisource-projection.xml'}]]});
