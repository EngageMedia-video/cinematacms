import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BulkUploadActionsProvider } from '../../BulkUploadActionsContext';
import { UploadFileRow } from './UploadFileRow';

const FILE = { id: 7, name: 'film.mp4', sizeBytes: 2048, progress: 40 };

function renderRow(file) {
	const actions = {
		pause: vi.fn(),
		resume: vi.fn(),
		cancel: vi.fn(),
		retry: vi.fn(),
		selectFileAgain: vi.fn(),
		reupload: vi.fn(),
		deleteFile: vi.fn(),
	};
	render(
		<BulkUploadActionsProvider value={actions}>
			<ul>
				<UploadFileRow file={file} />
			</ul>
		</BulkUploadActionsProvider>
	);
	return actions;
}

describe('UploadFileRow', () => {
	it('links to the sign-in page while the file waits for a sign-in', () => {
		renderRow({ ...FILE, uploadStatus: 'paused', error: 'Sign in again.', awaitingSignIn: true });

		expect(screen.getByRole('link', { name: 'Sign in (opens in a new tab)' })).toHaveAttribute(
			'href',
			'/accounts/login/'
		);
	});

	it('continues a file the browser can no longer read with the file selected again', async () => {
		const user = userEvent.setup();
		vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(() => {});
		const actions = renderRow({ ...FILE, uploadStatus: 'file-needed', error: 'Select it again.' });

		await user.click(screen.getByRole('button', { name: 'Select file' }));
		const selected = new File(['video'], 'film.mp4', { type: 'video/mp4' });
		fireEvent.change(document.querySelector('input[type="file"]'), { target: { files: [selected] } });

		expect(screen.getByText('Select it again.')).toBeInTheDocument();
		expect(actions.selectFileAgain).toHaveBeenCalledExactlyOnceWith(7, selected);
	});
});
