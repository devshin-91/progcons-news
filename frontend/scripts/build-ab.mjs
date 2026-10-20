import { spawnSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
const values={VITE_DATA_MODE:'api',VITE_API_BASE:'/api',VITE_CACHE_MODE:'off',VITE_DETAIL_LAYOUT:'full',VITE_AB_MODE:'true',VITE_METRICS_ENABLED:'true',VITE_TRACE_ENABLED:'true',VITE_AUTO_REFRESH_SECONDS:'60',VITE_RUN_ID:'frontend-ab'};
const result=spawnSync(process.execPath,['node_modules/vite/bin/vite.js','build','--outDir','dist-ab'],{stdio:'inherit',env:{...process.env,...values}});
if(result.status!==0)process.exit(result.status||1);
const pkg=JSON.parse(readFileSync('package.json','utf8'));
writeFileSync('dist-ab/build-info.json',JSON.stringify({frontend_version:pkg.version,backend_baseline:'0.16.65',build_kind:'frontend-ab',settings:values,lock_sha256:createHash('sha256').update(readFileSync('package-lock.json')).digest('hex')},null,2)+'\n');
