import { useState } from 'react';
import { expect, userEvent, within } from 'storybook/test';
import { Button } from '../Button';
import { ResumeUploadDialog } from './ResumeUploadDialog';

const ONE_FILE = [{ id: 'river', name: 'river-keepers-final.mp4', storedBytes: 734003200, totalBytes: 2147483648 }];
const THREE_FILES = [
	...ONE_FILE,
	{ id: 'lupa', name: 'lupa.mov', storedBytes: 52428800, totalBytes: 943718400 },
	{ id: 'watch', name: 'the-last-watch.mp4', storedBytes: 104857600, totalBytes: 1610612736 },
];

const meta = {
	title: 'Components/Overlays/Resume Upload Dialog',
	component: ResumeUploadDialog,
	tags: ['autodocs'],
	parameters: {
		docs: {
			description: {
				component:
					'Tells the uploader that the server already holds part of the files they picked, and that each upload continues from there. It is open while `uploads` has entries. Every way of closing it calls `onConfirm`, because the uploads wait for it.',
			},
		},
	},
	argTypes: {
		uploads: {
			control: 'object',
			description: 'Partly uploaded files as `{ id, name, storedBytes, totalBytes }`.',
			table: {
				type: { summary: 'Array<{ id, name, storedBytes, totalBytes }>' },
				defaultValue: { summary: '[]' },
			},
		},
		onConfirm: {
			action: 'confirmed',
			description: 'Called on OK, Escape, or a click outside the dialog.',
			table: { type: { summary: '() => void' } },
		},
	},
};

export default meta;

export const Default = {
	render: function ResumeUploadStory(args) {
		const [uploads, setUploads] = useState([]);
		return (
			<div className="flex min-h-[220px] items-center justify-center">
				<Button onClick={() => setUploads(ONE_FILE)}>SELECT FILE</Button>
				<ResumeUploadDialog
					uploads={uploads}
					onConfirm={() => {
						setUploads([]);
						args.onConfirm?.();
					}}
				/>
			</div>
		);
	},
	play: async ({ canvasElement }) => {
		await userEvent.click(within(canvasElement).getByRole('button', { name: 'SELECT FILE' }));
		const dialog = within(document.body).getByRole('dialog', { name: 'Part of this file is already uploaded' });
		await expect(dialog).toHaveTextContent('river-keepers-final.mp4');
		await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
	},
};

export const OpenPreview = {
	args: { uploads: ONE_FILE },
};

export const SeveralFiles = {
	args: { uploads: THREE_FILES },
};
