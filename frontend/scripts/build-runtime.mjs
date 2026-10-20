import {spawnSync} from 'node:child_process';
import {readFileSync,writeFileSync,readdirSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

export function sourceDigest(root='.') {
  const names=[];
  function walk(folder){for(const entry of readdirSync(join(root,folder),{withFileTypes:true})){const name=`${folder}/${entry.name}`;entry.isDirectory()?walk(name):names.push(name);}}
  walk('src');walk('public');walk('scripts');
  names.push(...readdirSync(root).filter(n=>/^(package(?:-lock)?\.json|index\.html|vite\.config\.ts|tsconfig.*\.json)$/.test(n)));
  const hash=createHash('sha256');
  for(const name of names.sort())hash.update(name).update('\0').update(readFileSync(join(root,name))).update('\0');
  return hash.digest('hex');
}
if(process.argv[1] && fileURLToPath(import.meta.url)===resolve(process.argv[1])) {
  const values={VITE_DATA_MODE:'api',VITE_API_BASE:'/api',VITE_CACHE_MODE:'off',VITE_DETAIL_LAYOUT:'full',VITE_AB_MODE:'false',VITE_DIAGNOSTICS_ENABLED:'false',VITE_METRICS_ENABLED:'false',VITE_TRACE_ENABLED:'false',VITE_AUTO_REFRESH_SECONDS:'60',VITE_RUN_ID:'runtime'};
  const result=spawnSync(process.execPath,['node_modules/vite/bin/vite.js','build','--outDir','dist-runtime'],{stdio:'inherit',env:{...process.env,...values}});
  if(result.status!==0)process.exit(result.status||1);
  const pkg=JSON.parse(readFileSync('package.json','utf8'));
  writeFileSync('dist-runtime/build-info.json',JSON.stringify({frontend_version:pkg.version,backend_baseline:'0.16.65',build_kind:'frontend-runtime',settings:values,source_sha256:sourceDigest(),lock_sha256:createHash('sha256').update(readFileSync('package-lock.json')).digest('hex')},null,2)+'\n');
}
