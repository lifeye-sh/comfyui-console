import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

function moduleUrl(path, replace = {}) {
  let js = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'),
    {compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText
  for (const [from, to] of Object.entries(replace)) js = js.replace(from, JSON.stringify(to))
  return 'data:text/javascript;base64,' + Buffer.from(js).toString('base64')
}
const parameters = moduleUrl('../src/v2/features/generate/workflowParameters.ts')
const { switchWorkflowInputs: migrate } = await import(moduleUrl('../src/v2/features/canvas-free/workflowSwitch.ts',
  { "'../generate/workflowParameters'": parameters }))
const spec = (key, type, extra={}) => ({key,type,label:key,...extra})
const wire = (id, port, mediaType='image') => ({id,port,mediaType,source:id,sourceHandle:'out',resourceId:Number(id)})

test('exact keys reserve inputs before renamed parameters and media slots', () => {
  const old = [spec('a','image'),spec('b','image'),spec('steps','int'),spec('cfg','float',{label:'引导强度'})]
  const next = [spec('new','image'),spec('a','image'),spec('guidance','slider',{label:'引导强度'}),spec('steps','int',{default:20})]
  const r=migrate(old,next,10,20,{steps:30,cfg:4.5},'', [wire('1','wf:10:0'),wire('2','wf:10:1')])
  assert.deepEqual(r.rewired,[{id:'1',port:'wf:20:1'},{id:'2',port:'wf:20:0'}])
  assert.equal(r.params.steps,30)
  assert.equal(r.params.guidance,4.5)
})

test('prompt key changes retain main and negative text and explicit connections override stored media', () => {
  const old=[spec('prompt','textarea'),spec('negative','text',{label:'负面提示词'}),spec('image','image')]
  const next=[spec('text','textarea'),spec('negative_prompt','text',{label:'负面提示词'}),spec('ref','image')]
  const r=migrate(old,next,1,2,{prompt:'主提示',negative:'负面',image:9},'old', [wire('5','wf:1:2')])
  assert.equal(r.prompt,'主提示')
  assert.equal(r.params.text,'主提示')
  assert.equal(r.params.negative_prompt,'负面')
  assert.equal(r.params.ref,undefined)
  assert.deepEqual(r.rewired,[{id:'5',port:'wf:2:2'}])
})

test('cache restores fields absent from intervening workflow; incompatible values use defaults', () => {
  const old=[spec('steps','int'),spec('sampler','select')]
  const next=[spec('steps','int',{max:50,default:20}),spec('sampler','select',{options:[{value:'new'}],default:'new'}),spec('denoise','float')]
  const r=migrate(old,next,1,2,{steps:100,sampler:'old'},'保留',[],{denoise:0.7})
  assert.deepEqual(r.params,{steps:20,sampler:'new',denoise:0.7})
  assert.equal(r.prompt,'保留')
})

test('over-capacity explicit inputs survive as unresolved wires and recover on returning to their workflow', () => {
  const old=[spec('images','image',{multiple:true})],next=[spec('ref','image')]
  const wires=[wire('1','wf:1:0'),wire('2','wf:1:0')]
  const r=migrate(old,next,1,2,{},'',wires)
  assert.deepEqual(r.rewired,[{id:'1',port:'wf:2:0'}])
  const returned=migrate(next,old,2,1,{},'', [wire('1','wf:2:0'),wire('2','wf:1:0')])
  assert.deepEqual(returned.rewired,[{id:'1',port:'wf:1:0'},{id:'2',port:'wf:1:0'}])
})

test('generic wires match by type; unmatched wires remain explicit and can match later', () => {
  const r=migrate([], [spec('audio','audio'),spec('image','image')],0,2,{},'',[
    wire('1','in','video'),wire('2','in','image'),wire('3','in','audio')])
  assert.deepEqual(r.rewired,[{id:'1',port:'wf:unmatched:1'},{id:'2',port:'wf:2:1'},{id:'3',port:'wf:2:0'}])
  const later=migrate([], [spec('video','video')],2,3,{},'',[wire('1','wf:unmatched:1','video')])
  assert.deepEqual(later.rewired,[{id:'1',port:'wf:3:0'}])
})

test('stored media supports single-to-multiple conversion with masks; missing arrays do not crash',()=>{
  const r=migrate([spec('ref','image')],[spec('images','image',{multiple:true})],1,2,{ref:8,ref__mask:12},'',[])
  assert.deepEqual(r.params,{images:[8],images__mask:12})
  assert.doesNotThrow(()=>migrate([spec('ref','image')],[spec('ref','image')],1,2,{ref:[]},'',[]))
})


test('text fields with renamed prompt keys follow server priority and preserve the negative prompt',()=>{
 const old=[spec('negative','textarea',{label:'负面提示词'}),spec('positive','text',{label:'画面提示词',required:true})]
 const next=[spec('text','text',{label:'画面提示词',required:true}),spec('negative','textarea',{label:'负面提示词'})]
 const r=migrate(old,next,1,2,{positive:'主体动作',negative:'模糊'},'旧正文',[])
 assert.equal(r.params.text,'主体动作')
 assert.equal(r.params.negative,'模糊')
})

test('multiple media split into available single slots after reserving named connections',()=>{
 const old=[spec('refs','image',{label:'参考',multiple:true}),spec('last','image',{label:'尾帧'})]
 const next=[spec('ref','image'),spec('last','image',{label:'尾帧'}),spec('extra','image')]
 const r=migrate(old,next,1,2,{},'',[wire('1','wf:1:0'),wire('2','wf:1:0'),wire('3','wf:1:1')])
 assert.equal(r.rewired.find(w=>w.id==='3').port,'wf:2:1')
 assert.equal(new Set(r.rewired.map(w=>w.port)).size,3)
})
