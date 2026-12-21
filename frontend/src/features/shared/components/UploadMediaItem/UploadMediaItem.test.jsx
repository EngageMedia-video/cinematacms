import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { UploadMediaItem } from './UploadMediaItem';

describe('UploadMediaItem', () => {
	it('renders uploading progress with pause and cancel actions', async () => {
		const user = userEvent.setup();
		const onPause = vi.fn();

		render(<UploadMediaItem title="Road home.mp4" fileSize={1024 ** 2 * 7.5} progress={80} onPause={onPause} />);

		expect(screen.getByText('Road home.mp4')).toBeInTheDocument();
		expect(screen.getByRole('progressbar', { name: 'Road home.mp4 upload progress' })).toHaveAttribute(
			'aria-valuenow',
			'80'
		);
		expect(screen.getByText('80% (7.5 MB)')).toBeInTheDocument();

		await user.click(screen.getByRole('button', { name: 'Pause' }));

		expect(onPause).toHaveBeenCalledTimes(1);
		expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
	});

	it('renders complete state with green completion copy and completion actions', () => {
		render(<UploadMediaItem status="complete" title="Finished.mp4" fileSize="12 MB" />);

		expect(screen.getByText('Complete')).toHaveClass('text-text-success');
		expect(screen.getByText('100% (12 MB)')).toHaveClass('text-text-muted');
		expect(screen.getByRole('button', { name: 'Reupload' })).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument();
	});

	it('links to the sign-in page in a new tab while an upload waits for a sign-in', () => {
		const { rerender } = render(
			<UploadMediaItem
				status="paused"
				statusText="Your session ended. Sign in again in another tab, then continue this upload."
				signInHref="/accounts/login/"
				title="Road home.mp4"
			/>
		);

		const link = screen.getByRole('link', { name: 'Sign in (opens in a new tab)' });
		expect(link).toHaveAttribute('href', '/accounts/login/');
		expect(link).toHaveAttribute('target', '_blank');
		expect(screen.getByRole('button', { name: 'Continue' })).toBeInTheDocument();

		rerender(<UploadMediaItem status="paused" title="Road home.mp4" />);

		expect(screen.queryByRole('link')).not.toBeInTheDocument();
	});

	it('asks for the file again and passes the selected file on', async () => {
		const user = userEvent.setup();
		const onSelectFile = vi.fn();
		const openPicker = vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(() => {});
		const { container } = render(
			<UploadMediaItem
				status="file-needed"
				statusText="The browser can no longer read this file. Select it again to continue the upload."
				title="Road home.mp4"
				onSelectFile={onSelectFile}
			/>
		);

		await user.click(screen.getByRole('button', { name: 'Select file' }));
		const file = new File(['video'], 'Road home.mp4', { type: 'video/mp4' });
		fireEvent.change(container.querySelector('input[type="file"]'), { target: { files: [file] } });

		expect(openPicker).toHaveBeenCalledTimes(1);
		expect(onSelectFile).toHaveBeenCalledWith(file);
		expect(
			screen.getByText('The browser can no longer read this file. Select it again to continue the upload.')
		).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
		openPicker.mockRestore();
	});

	it('renders failed state with retry and delete actions', () => {
		render(<UploadMediaItem status="failed" title="Broken.mp4" />);

		expect(screen.getAllByText('Upload failed')[0]).toHaveClass('text-text-danger');
		expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
		expect(screen.getByText('Broken.mp4').closest('article')).toHaveClass('bg-bg-surface');
		expect(screen.getByText('Broken.mp4').closest('article')).not.toHaveClass(
			'border-border-danger',
			'bg-bg-danger-subtle/30'
		);
	});
});
