import { useEffect, useState } from 'react';
import {
	ensureSidebarStoryMediaCMS,
	LazySidebarComponent,
	SidebarStorySurface,
} from '../storybook/sidebarStoryHelpers';

function SidebarStoryPreview(props) {
	return <LazySidebarComponent loadComponent={() => import('../shell/Sidebar')} exportName="Sidebar" {...props} />;
}

// Loaded after ensureSidebarStoryMediaCMS, since the legacy layout store reads window.MediaCMS.
function loadUiLayoutStore() {
	return import('../../../shared/stores/uiLayoutStore.js').then((mod) => mod.default);
}

function toggleStorySidebar() {
	loadUiLayoutStore().then((store) => store.getState().toggleSidebar());
}

function SidebarStoryContent() {
	const [sidebarVisible, setSidebarVisible] = useState(false);

	useEffect(() => {
		ensureSidebarStoryMediaCMS();

		let unsubscribe = () => {};
		loadUiLayoutStore().then((store) => {
			setSidebarVisible(store.getState().sidebarVisible);
			unsubscribe = store.subscribe((state) => setSidebarVisible(state.sidebarVisible));
		});

		return () => unsubscribe();
	}, []);

	return (
		<div
			className={`min-h-screen p-10 transition-[margin-left] duration-200 ${sidebarVisible ? 'ml-[280px]' : 'ml-0'}`}
		>
			<p className="caption-caption-10-semibold uppercase tracking-[0.18em] text-cinemata-pacific-deep-500 dark:text-cinemata-strait-blue-300">
				Preview Shell
			</p>
			<h2 className="heading-h4-32-medium mt-4 text-text-strong">Sidebar baseline for the upcoming revamp</h2>
			<p className="body-body-16-regular mt-3 max-w-xl text-cinemata-pacific-deep-600 dark:text-cinemata-pacific-deep-300">
				This canvas keeps the copied sidebar fixed on the left and gives the story enough viewport space to
				preview its current production spacing, footer behavior, and navigation stack.
			</p>
			<button onClick={toggleStorySidebar}>Test</button>
		</div>
	);
}

const meta = {
	title: 'Components/Overlays/Sidebar/Sidebar',
	component: SidebarStoryPreview,
	tags: ['autodocs'],
	parameters: {
		layout: 'fullscreen',
		docs: {
			description: {
				component:
					'Current shared sidebar shell copied from the legacy sidebar. This is the full baseline preview before the revamp work starts.',
			},
		},
	},
	decorators: [
		(Story) => (
			<SidebarStorySurface>
				<Story />
				<SidebarStoryContent />
			</SidebarStorySurface>
		),
	],
};

export default meta;

export const Default = {};
