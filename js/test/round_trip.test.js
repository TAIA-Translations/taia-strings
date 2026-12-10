// The acceptance criterion: push the committed Docusaurus fixtures to a fake Taia,
// translate and approve some strings server-side, pull `sl` and `de` back, and check the
// resulting code.json files are exactly right (port of tests/test_round_trip.py).

import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { PROJECT_ID, assert, readJson, scene } from './helpers.js';

test('full push/pull round trip on the committed fixtures', async (t) => {
  const { repo, fake, run } = await scene(t);
  fake.addJob(PROJECT_ID, 'sl');
  fake.addJob(PROJECT_ID, 'de');
  const file = (locale) => path.join(repo, 'i18n', locale, 'code.json');
  const enBefore = readJson(file('en'));
  const slBefore = readJson(file('sl'));

  const push = await run(['push', '--json']);
  assert.equal(push.exitCode, 0, push.stderr);
  // Two jobs registered (sl, de): created is per (key, language).
  assert.equal(push.json().created, Object.keys(enBefore).length * 2);
  assert.deepEqual(push.json().skipped, []);

  const sl = {
    'homepage.title': 'Prevedi karkoli',
    'homepage.subtitle': 'AI prevajanje, tvoji urejevalniki in strokovni prevajalci na enem mestu.',
    'nav.pricing': 'Cenik',
    'nav.docs': 'Docs',
    'cta.getStarted': 'Začni',
    'cta.bookADemo': 'Rezerviraj predstavitev',
    'footer.rights': '© Taia Translations Ltd. Vse pravice pridržane.',
    'editor.tagWarning': 'Oznake tega segmenta se ne ujemajo z izvirnikom.',
    'editor.approve': 'Odobri',
    'onboarding.welcome': 'Vse pripravljeno. Prevedimo tvojo prvo datoteko.',
    'billing.vatNotice': 'Cene ne vključujejo DDV, razen če ni drugače navedeno.',
    // support.contactUs deliberately left untranslated
  };
  for (const [k, v] of Object.entries(sl)) fake.setTranslation(PROJECT_ID, k, 'sl', v);
  const de = {
    'homepage.title': 'Übersetze alles',
    'homepage.subtitle': 'KI-Übersetzung, eigene Editoren und professionelle Linguisten an einem Ort.',
    'nav.pricing': 'Preise',
    'cta.getStarted': 'Loslegen',
    'footer.rights': '© Taia Translations Ltd. Alle Rechte vorbehalten.',
  };
  for (const [k, v] of Object.entries(de)) fake.setTranslation(PROJECT_ID, k, 'de', v);
  fake.setTranslation(PROJECT_ID, 'nav.docs', 'de', 'Dokumente (Entwurf)', 'draft');

  const pull = await run(['pull', '--locale', 'sl', '--locale', 'de', '--json']);
  assert.equal(pull.exitCode, 0, pull.stderr);
  assert.equal(pull.json().sl.written, Object.keys(sl).length);
  assert.equal(pull.json().de.written, Object.keys(de).length);

  const slAfter = readJson(file('sl'));
  const deAfter = readJson(file('de'));
  for (const [k, v] of Object.entries(sl)) assert.equal(slAfter[k].message, v);
  assert.equal(slAfter['homepage.title'].description, slBefore['homepage.title'].description);
  assert.ok(!('max_length' in (slAfter['editor.tagWarning'] ?? {})));
  assert.ok(!('support.contactUs' in slAfter));
  assert.equal(slAfter['nav.docs'].message, 'Docs');
  for (const [k, v] of Object.entries(de)) assert.equal(deAfter[k].message, v);
  assert.ok(!('nav.docs' in deAfter));
  const rawDe = fs.readFileSync(file('de'), 'utf-8');
  assert.ok(rawDe.includes('Übersetze alles') && !rawDe.includes('\\u'));

  const slBytes = fs.readFileSync(file('sl'));
  const deBytes = fs.readFileSync(file('de'));
  const second = await run(['pull', '--locale', 'sl', '--locale', 'de', '--json']);
  assert.equal(second.exitCode, 0);
  assert.equal(second.json().sl.unchanged, true);
  assert.equal(second.json().de.unchanged, true);
  assert.ok(fs.readFileSync(file('sl')).equals(slBytes));
  assert.ok(fs.readFileSync(file('de')).equals(deBytes));
});
