import { expect, within } from 'storybook/test';
import { RestrictedMediaGate } from './RestrictedMediaGate';

// The gate reads the media page's server-rendered `MediaCMS` global.
function withMediaPageGlobal(Story, { parameters }) {
	globalThis.MediaCMS = parameters.mediaCMS;
	return <Story />;
}

const meta = {
	title: 'Components/Overlays/Restricted Media Gate',
	component: RestrictedMediaGate,
	tags: ['autodocs'],
	decorators: [withMediaPageGlobal],
	parameters: {
		mediaCMS: {
			media_friendly_token: 'xK2m9Qa1',
			media_owner_name: 'Likhang Mulat',
			media_owner_url: '/user/likhang-mulat/about',
			media_poster_url: '',
		},
		docs: {
			description: {
				component:
					"Stands in for the player on a restricted film. It shows the poster behind a dark overlay, with the password dialog open on top, and reads the film and its uploader from the media page's `MediaCMS` global. The poster styles live in the media page stylesheet, so this preview shows the player area and the dialog only.",
			},
		},
	},
	argTypes: {
		viewerClassname: {
			control: 'text',
			description: 'Classes of the player area the gate replaces.',
			table: { type: { summary: 'string' } },
		},
		onPasswordSuccess: {
			action: 'unlocked',
			description: 'Called with the access token after a correct password.',
			table: { type: { summary: '(token: string) => void' } },
		},
	},
	args: {
		viewerClassname: 'relative aspect-video w-[640px] overflow-hidden rounded-ds-4 bg-bg-chrome',
	},
};

export default meta;

export const OpenPreview = {
	play: async () => {
		await expect(
			await within(document.body).findByRole('dialog', { name: 'Enter password to view media' })
		).toBeVisible();
	},
};
