import { useEffect, useState } from 'react';
import { expect, fn, userEvent, within } from 'storybook/test';
import { Button } from '../Button';
import { UnsavedChangesDialog } from './UnsavedChangesDialog';

const meta = {
	title: 'Components/Overlays/Unsaved Changes Dialog',
	component: UnsavedChangesDialog,
	tags: ['autodocs'],
	parameters: {
		docs: {
			description: {
				component:
					'Asks before leaving a page with unsaved edits. Closing the dialog any other way counts as Stay, so edits are never dropped by accident.',
			},
		},
	},
	argTypes: {
		open: {
			control: 'boolean',
			description: 'Whether the dialog shows.',
			table: { type: { summary: 'boolean' } },
		},
		onStay: {
			action: 'stay',
			description: 'Called on Stay, Escape, or a click outside the dialog.',
			table: { type: { summary: '() => void' } },
		},
		onLeave: {
			action: 'leave',
			description: 'Called on Leave.',
			table: { type: { summary: '() => void' } },
		},
	},
};

export default meta;

export const Default = {
	args: { open: false },
	render: function UnsavedChangesStory(args) {
		const [open, setOpen] = useState(args.open);
		useEffect(() => {
			setOpen(args.open);
		}, [args.open]);
		return (
			<div className="flex min-h-[220px] items-center justify-center">
				<Button onClick={() => setOpen(true)}>LEAVE PAGE</Button>
				<UnsavedChangesDialog
					open={open}
					onStay={() => {
						setOpen(false);
						args.onStay?.();
					}}
					onLeave={() => {
						setOpen(false);
						args.onLeave?.();
					}}
				/>
			</div>
		);
	},
	play: async ({ canvasElement }) => {
		await userEvent.click(within(canvasElement).getByRole('button', { name: 'LEAVE PAGE' }));
		const dialog = within(document.body).getByRole('dialog', { name: 'Leave this page?' });
		await expect(dialog).toBeVisible();
		await userEvent.click(within(dialog).getByRole('button', { name: 'Stay' }));
	},
};

export const OpenPreview = {
	args: { open: true, onStay: fn(), onLeave: fn() },
	parameters: {
		docs: {
			story: { inline: false, iframeHeight: 420 },
		},
	},
};
