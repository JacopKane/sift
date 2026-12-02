import { createHash } from 'node:crypto';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { basename, join } from 'node:path';
import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

// What the built page is made from. tests/steps/test_page.py holds the same list
// and works out the same sum, so a build older than its source fails there.
const FINGERPRINTED = ['src', 'static', 'package-lock.json', 'svelte.config.js', 'vite.config.ts'];

const sha256 = (/** @type {string | Buffer} */ data) =>
	createHash('sha256').update(data).digest('hex');

/** @type {(path: string) => string[]} */
const filesUnder = (path) => {
	if (basename(path).startsWith('.')) return [];
	if (!statSync(join(import.meta.dirname, path)).isDirectory()) return [path];
	return readdirSync(join(import.meta.dirname, path)).flatMap((name) =>
		filesUnder(`${path}/${name}`)
	);
};

const fingerprint = () =>
	sha256(
		FINGERPRINTED.flatMap(filesUnder)
			.sort()
			.map((path) => `${sha256(readFileSync(join(import.meta.dirname, path)))}  ${path}\n`)
			.join('')
	);

/** @type {import('@sveltejs/kit').Config} */
export default {
	preprocess: vitePreprocess(),
	kit: {
		version: { name: fingerprint() },
		// Built to static files that FastAPI serves directly. No node server to run
		// alongside the Python one, and the whole app stays a single process.
		adapter: adapter({ pages: '../sift/api/static', assets: '../sift/api/static', fallback: 'index.html' })
	}
};
