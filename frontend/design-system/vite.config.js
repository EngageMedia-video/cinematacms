import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import autoprefixer from 'autoprefixer';
import { JSDOM } from 'jsdom';
import { defineConfig } from 'vite';
import appConfig, { sourcePlugins } from '../vite.config.js';

const frontendRoot = fileURLToPath(new URL('..', import.meta.url));

// Consumers inline bundle.js in a <script>, where these sequences would end or
// escape the element. Every occurrence sits in a string or regex literal, where
// \x3C is the same character; anywhere else the escape is a syntax error that
// the catalog step below reports when it runs the bundle. It runs after
// minification, which would turn \x3C back into <.
const inlineSafeScript = {
	name: 'design-system-inline-safe-script',
	generateBundle(_, bundle) {
		for (const file of Object.values(bundle)) {
			if (file.type === 'chunk') {
				file.code = file.code.replace(/<(!--|\/script)/gi, '\\x3C$1');
			}
		}
	},
};

// A module namespace lists its exports alphabetically. Storybook's own builder
// records the source order as __namedExportsOrder; the cards show stories in it.
const storyExportOrder = {
	name: 'design-system-story-export-order',
	enforce: 'post',
	transform(code, id) {
		if (!id.endsWith('.stories.jsx')) return null;
		const names = this.parse(code)
			.body.filter((node) => node.type === 'ExportNamedDeclaration' && node.declaration)
			.flatMap((node) => node.declaration.declarations?.map((declarator) => declarator.id.name) ?? []);
		return { code: `${code}\nexport const __namedExportsOrder = ${JSON.stringify(names)};`, map: null };
	},
};

// The artifact loads fonts from tokens.json, so bundle.css carries no @font-face.
const dropFontFaces = {
	postcssPlugin: 'design-system-drop-font-faces',
	AtRule: {
		'font-face': (rule) => rule.remove(),
	},
};

// Runs the built bundle once, as a browser would, and saves its catalog for
// scripts/build_design_system.py.
const writeCatalog = {
	name: 'design-system-catalog',
	writeBundle({ dir }) {
		const dom = new JSDOM('<!doctype html><html><body></body></html>', { runScripts: 'outside-only' });
		dom.window.eval(readFileSync(join(dir, 'bundle.js'), 'utf8'));
		writeFileSync(join(dir, 'catalog.json'), `${JSON.stringify(dom.window.Cinemata.catalog, null, '\t')}\n`);
		dom.window.close();
	},
};

export default defineConfig({
	root: frontendRoot,
	plugins: [...sourcePlugins(), storyExportOrder, inlineSafeScript, writeCatalog],
	define: {
		'process.env.NODE_ENV': JSON.stringify('production'),
	},
	css: {
		...appConfig.css,
		postcss: { plugins: [autoprefixer(), dropFontFaces] },
	},
	build: {
		outDir: 'build/design-system/bundle',
		emptyOutDir: true,
		lib: {
			entry: 'design-system/index.jsx',
			formats: ['iife'],
			name: 'CinemataBundle',
			fileName: () => 'bundle.js',
			cssFileName: 'bundle',
		},
	},
});
