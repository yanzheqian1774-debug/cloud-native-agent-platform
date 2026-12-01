import {test,expect} from '@playwright/test';
for(const width of [1440,390])test(`authorized verified report inline and refresh ${width}`,async({page},info)=>{
 const writes:string[]=[];await page.route('**/api/workbench/**',route=>{writes.push(route.request().method());return route.abort()});
 await page.setViewportSize({width,height:1000});await page.goto('/tests/native-data-result/preview.html');
 const report=page.getByRole('region',{name:'自主资料分析结果'});await expect(report).toBeVisible();
 await expect(report.getByRole('table').first()).toBeVisible();
 await expect(report).toContainText('2026-09-20');await expect(report).toContainText('A');
 await expect(report).toContainText('60');await expect(report).toContainText('15');
 await report.getByText('查看逐步分析过程与核验依据').click();await expect(report).toContainText('核对对应原始行');await expect(report).toContainText('独立核验通过');
 expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width+1);
 await page.screenshot({path:info.outputPath(`native-result-${width}.png`),fullPage:true});
 await page.reload();await expect(report).toContainText('不代表业务问题已解决');expect(writes).toEqual([]);
});
for(const mode of ['raw-only','report-mismatch','source-mismatch','adapter-mismatch','executor-mismatch','unreadable'])test(`cannot promote ${mode} to report`,async({page})=>{
 await page.goto('/tests/native-data-result/preview.html?mode='+mode);
 await expect(page.getByRole('region',{name:'自主资料分析结果'})).toHaveCount(0);
 await expect(page.getByRole('table')).toHaveCount(0);
});

// Legacy text artifacts have no native executor claim; preserve their original reader.
test('legacy plain text keeps original artifact reader',async()=>{
 const {nativeDataExecutorMatches,nativeDataReport}=await import('../../src/problems/nativeDataReport');
 expect(nativeDataExecutorMatches('原始文本成果',undefined)).toBe(true);
 expect(nativeDataReport('原始文本成果')).toBeNull();
});

for(const width of [1280,390])test(`sales Native verified report and original rows ${width}`,async({page})=>{
 const writes:string[]=[];await page.route('**/api/workbench/**',route=>{writes.push(route.request().method());return route.abort()});await page.setViewportSize({width,height:1000});await page.goto('/tests/native-data-result/preview.html?mode=sales');
 const report=page.getByRole('region',{name:'自主资料分析结果'});await expect(report).toBeVisible();await expect(report).toContainText('2026-08 → 2026-09');await expect(report).toContainText('不含税净销售额');await expect(report).toContainText('各币种分别核算');await expect(report).toContainText('CNY');await expect(report).toContainText('EUR');await expect(report).toContainText('JPY');await report.getByRole('button',{name:'区域',exact:true}).click();await report.getByRole('button',{name:'North',exact:true}).click();await expect(report.getByRole('region',{name:'销售贡献来源明细'})).toContainText('S03');await expect(report).toContainText('不能据此确定原因');await page.reload();await expect(report).toBeVisible();expect(writes).toEqual([]);
});
for(const mode of ['sales-source-schema','sales-no-proof','sales-wrong-executor'])test(`sales Native rejects ${mode}`,async({page})=>{await page.goto('/tests/native-data-result/preview.html?mode='+mode);await expect(page.getByRole('region',{name:'自主资料分析结果'})).toHaveCount(0);await expect(page.getByRole('table')).toHaveCount(0)});
