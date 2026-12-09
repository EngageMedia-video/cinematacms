import { describe, expect, it } from 'vitest';
import viteConfig from '../../vite.config.js?raw';

const entryFiles = Object.keys(import.meta.glob(['./*.js', '!./*.test.js']))
	.map((path) => path.slice(2, -3))
	.sort();
const featureDirectories = [
	...new Set(Object.keys(import.meta.glob('../features/*/**')).map((path) => path.split('/')[2])),
];
const kebabCase = /^[a-z0-9]+(-[a-z0-9]+)*$/;

describe('frontend entries', () => {
	it('builds every entry file under its own kebab-case name', () => {
		const missing = entryFiles.filter((name) => {
			const key = name.includes('-') ? `'${name}'` : name;
			return !viteConfig.includes(`${key}: 'src/entries/${name}.js'`);
		});
		expect(missing).toEqual([]);
		expect(entryFiles.filter((name) => !kebabCase.test(name))).toEqual([]);
	});

	it('names every feature directory in kebab case', () => {
		expect(featureDirectories.length).toBeGreaterThan(5);
		expect(featureDirectories.filter((name) => !kebabCase.test(name))).toEqual([]);
	});
});
