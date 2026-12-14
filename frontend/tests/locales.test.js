import test from 'node:test'
import assert from 'node:assert/strict'
import {chooseLocale,enabledLocales} from '../src/locales.js'

test('only enabled locales are offered and an old disabled preference is ignored',()=>{
  const allowed=enabledLocales('en,de')
  assert.deepEqual(allowed,['en'])
  assert.equal(chooseLocale(allowed,'ru',['ru-RU'],'en'),'en')
})

test('server default is used when browser language is disabled or unsupported',()=>{
  const allowed=enabledLocales('ru, en')
  assert.equal(chooseLocale(allowed,null,[],'en'),'en')
  assert.equal(chooseLocale(allowed,null,['ko-KR'],'ru'),'ru')
  assert.equal(chooseLocale(allowed,null,['de-DE','en-GB'],'ru'),'en')
  assert.equal(chooseLocale(allowed,'ru',['en-US'],'en'),'ru')
})
