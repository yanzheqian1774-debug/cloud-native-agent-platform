import {defineConfig} from '@playwright/test';
export default defineConfig({testDir:'./tests/resource-management',testMatch:['conversation-catalogue-pure.spec.ts','conversation-catalogue-selection-pure.spec.ts','conversation-catalogue-dialogue-pure.spec.ts'],workers:1,retries:0,reporter:[['list'],['junit',{outputFile:'../../../CATALOGUE_SELECTION_PURE.xml'}]]});
