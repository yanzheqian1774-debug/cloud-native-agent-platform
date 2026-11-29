import {test,expect} from '@playwright/test';
import {resolve} from 'node:path';
for(const width of [1280,390])test(`preview ${width} preserves rules and labels advice`,async({page})=>{
 await page.setViewportSize({width,height:900});let apiCalls=0;
 await page.route('**/api/**',async route=>{apiCalls++;await route.abort()});
 await page.goto('/tests/semantic-document/index.html');
 const advice=page.getByRole('region',{name:'补充语义建议'});
 await expect(advice).toBeVisible();await expect(advice).toContainText('模型判断');
 await expect(advice).toContainText('不证明建议正确');
 await advice.getByText('查看原文依据',{exact:true}).click();
 await expect(advice).toContainText('第 21 行');
 await advice.getByText('建议核对标准（尚未采用）',{exact:true}).click();
 await expect(advice).toContainText('这是建议标准，尚未采用');
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
 await page.screenshot({path:resolve('../../../ui',`semantic-${width}.png`),fullPage:true});
 expect(apiCalls).toBe(0);
});
