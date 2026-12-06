import { useEffect, useState } from 'react';
import { expect, userEvent, within } from 'storybook/test';
import { Button } from '../Button';
import { PasswordDialog } from './PasswordDialog';

const meta = {
	title: 'Components/Overlays/Password Dialog',
	component: PasswordDialog,
	tags: ['autodocs'],
	parameters: {
		docs: {
			description: {
				component:
					"Asks for the password of a restricted film. It posts the password to the media's password endpoint and hands the returned access token to `onSuccess`. A wrong password clears the field and shows the error. Storybook has no endpoint, so UNLOCK shows the generic error there.",
			},
		},
	},
	argTypes: {
		open: {
			control: 'boolean',
			description: 'Whether the dialog shows.',
			table: { type: { summary: 'boolean' } },
		},
		onOpenChange: {
			action: 'open-changed',
			description: 'Called when the dialog asks to open or close.',
			table: { type: { summary: '(open: boolean) => void' } },
		},
		friendlyToken: {
			control: 'text',
			description: "The media's friendly token, used in the endpoint path.",
			table: { type: { summary: 'string' } },
		},
		ownerName: {
			control: 'text',
			description: 'Uploader to ask for access. Without it the text stays generic.',
			table: { type: { summary: 'string' } },
		},
		ownerUrl: {
			control: 'text',
			description: "Link to the uploader's About page.",
			table: { type: { summary: 'string' } },
		},
		onSuccess: {
			action: 'unlocked',
			description: 'Called with the access token after a correct password.',
			table: { type: { summary: '(token: string) => void' } },
		},
	},
	args: {
		open: false,
		friendlyToken: 'xK2m9Qa1',
		ownerName: 'Likhang Mulat',
		ownerUrl: '/user/likhang-mulat/about',
	},
};

export default meta;

export const Default = {
	render: function PasswordStory(args) {
		const [open, setOpen] = useState(args.open);
		useEffect(() => {
			setOpen(args.open);
		}, [args.open]);
		return (
			<div className="flex min-h-[220px] items-center justify-center">
				<Button onClick={() => setOpen(true)}>WATCH FILM</Button>
				<PasswordDialog
					{...args}
					open={open}
					onOpenChange={(next) => {
						setOpen(next);
						args.onOpenChange?.(next);
					}}
				/>
			</div>
		);
	},
	play: async ({ canvasElement }) => {
		await userEvent.click(within(canvasElement).getByRole('button', { name: 'WATCH FILM' }));
		const dialog = within(document.body).getByRole('dialog', { name: 'Enter password to view media' });
		await expect(within(dialog).getByRole('button', { name: 'UNLOCK' })).toBeDisabled();
		await expect(within(dialog).getByRole('link', { name: 'Likhang Mulat' })).toBeVisible();
	},
};

export const OpenPreview = {
	args: { open: true },
	parameters: {
		docs: {
			story: { inline: false, iframeHeight: 520 },
		},
	},
};

export const WithoutOwner = {
	args: { open: true, ownerName: '', ownerUrl: '' },
	parameters: {
		docs: {
			story: { inline: false, iframeHeight: 520 },
		},
	},
};
