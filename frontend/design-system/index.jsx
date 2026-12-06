import '../src/static/lib/material-icons/material-icons.css';
import '../src/features/shared/components/storybook-preview.scss';
import '../src/static/css/tailwind.css';
import { composeStories } from '@storybook/react-vite';
import { storyNameFromExport } from 'storybook/internal/csf';
import * as React from 'react';
import * as ReactDOM from 'react-dom';
import { createRoot, hydrateRoot } from 'react-dom/client';
import * as shared from '../src/features/shared/components';
import { catalog } from './catalog';

const STORY_ROOT = '../src/features/shared/components/';
const storyModules = import.meta.glob('../src/features/shared/components/**/*.stories.jsx', { eager: true });

function loadEntry(entry) {
	const module = storyModules[STORY_ROOT + entry.story];
	if (!module) {
		throw new Error(`design-system catalog: ${entry.name} names ${entry.story}, which is not a story file`);
	}
	const composed = composeStories(module);
	const shown = entry.stories ?? module.__namedExportsOrder.filter((key) => composed[key]);
	const unknown = shown.filter((key) => !composed[key]);
	if (unknown.length) {
		throw new Error(`design-system catalog: ${entry.story} has no story ${unknown.join(', ')}`);
	}
	return { ...entry, meta: module.default, composed, shown };
}

const entries = catalog.map(loadEntry);

/** The name Storybook shows: the story's own `name`, else the export name in words. */
function storyLabel(key, story) {
	return story.storyName && story.storyName !== key ? story.storyName : storyNameFromExport(key);
}

function describe({ name, group, height, story, meta, composed, shown }) {
	return {
		name,
		group,
		height,
		story: `src/features/shared/components/${story}`,
		title: meta.title ?? '',
		hasComponent: Boolean(meta.component),
		description: meta.parameters?.docs?.description?.component ?? '',
		props: Object.entries(meta.argTypes ?? {})
			.filter(([, argType]) => !argType.table?.disable)
			.map(([prop, argType]) => ({
				name: prop,
				description: argType.description ?? '',
				type: argType.table?.type?.summary ?? '',
				defaultValue: argType.table?.defaultValue?.summary ?? '',
			})),
		stories: shown.map((key) => ({
			name: storyLabel(key, composed[key]),
			description: composed[key].parameters?.docs?.description?.story ?? '',
		})),
	};
}

function syncColorMode() {
	const root = document.documentElement;
	const mode = root.dataset.theme === 'light' ? 'light' : 'dark';
	root.classList.toggle('dark', mode === 'dark');
	document.body.classList.toggle('light_theme', mode === 'light');
	document.body.classList.toggle('dark_theme', mode === 'dark');
	root.style.colorScheme = mode;
}

function followColorMode() {
	if (!document.body) {
		document.addEventListener('DOMContentLoaded', followColorMode, { once: true });
		return;
	}
	syncColorMode();
	new MutationObserver(syncColorMode).observe(document.documentElement, {
		attributes: true,
		attributeFilter: ['data-theme'],
	});
}

function mount(element, node) {
	const root = createRoot(element);
	root.render(node);
	return root;
}

function StoryGallery({ entry }) {
	return (
		<div className="flex flex-col gap-6 p-6">
			{entry.shown.map((key) => {
				const Story = entry.composed[key];
				return (
					<section key={key} className="flex flex-col items-start gap-2">
						<p className="body-body-12-regular m-0 text-text-muted">{storyLabel(key, Story)}</p>
						<Story />
					</section>
				);
			})}
		</div>
	);
}

function renderStories(element, name) {
	const entry = entries.find((candidate) => candidate.name === name);
	if (!entry) {
		throw new Error(`Cinemata has no component ${name}`);
	}
	return mount(element, <StoryGallery entry={entry} />);
}

const reactDom = { ...ReactDOM, createRoot, hydrateRoot };

window.Cinemata = {
	...shared,
	...Object.fromEntries(entries.map((entry) => [entry.name, entry.meta.component])),
	stories: Object.fromEntries(entries.map((entry) => [entry.name, entry.composed])),
	catalog: {
		components: entries.map(describe),
		storyFiles: Object.keys(storyModules).map((path) => path.slice(STORY_ROOT.length)),
	},
	React,
	ReactDOM: reactDom,
	mount,
	renderStories,
};
window.React ??= React;
window.ReactDOM ??= reactDom;

followColorMode();
