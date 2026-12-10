import { describe, expect, it } from 'vitest';
import viteConfig from '../../vite.config.js';

const entryFiles = Object.keys(import.meta.glob(['./*.js', '!./*.test.js']))
	.map((path) => path.slice(2, -3))
	.sort();
const featureDirectories = [
	...new Set(Object.keys(import.meta.glob('../features/*/**')).map((path) => path.split('/')[2])),
];
const kebabCase = /^[a-z0-9]+(-[a-z0-9]+)*$/;

describe('frontend entries', () => {
	it('builds every entry file under its own kebab-case name', () => {
		const inputs = viteConfig.build.rollupOptions.input;
		const missing = entryFiles.filter((name) => inputs[name] !== `src/entries/${name}.js`);
		expect(missing).toEqual([]);
		expect(entryFiles.filter((name) => !kebabCase.test(name))).toEqual([]);
	});

	it('points every Vite input at a file that exists', () => {
		const files = new Set(
			Object.keys(import.meta.glob('/src/**/*.{js,jsx,css,scss}')).map((path) => path.slice(1))
		);
		const inputs = Object.values(viteConfig.build.rollupOptions.input);
		expect(inputs.filter((input) => !files.has(input))).toEqual([]);
	});

	it('names every feature directory in kebab case', () => {
		expect(featureDirectories.length).toBeGreaterThan(5);
		expect(featureDirectories.filter((name) => !kebabCase.test(name))).toEqual([]);
	});
});
