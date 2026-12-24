import { fireEvent, render, screen } from '@testing-library/react';
import { FinalSettingsSection } from './FinalSettingsSection';

const STATUS_OPTIONS = [
	{ value: 'public', label: 'Public' },
	{ value: 'private', label: 'Private' },
	{ value: 'restricted', label: 'Restricted' },
	{ value: 'unlisted', label: 'Unlisted' },
];

function createEditState(overrides = {}) {
	return {
		enableComments: true,
		setEnableComments: vi.fn(),
		allowDownload: true,
		setAllowDownload: vi.fn(),
		mediaStatus: 'public',
		setMediaStatus: vi.fn(),
		password: '',
		setPassword: vi.fn(),
		errors: {},
		expireEnabled: false,
		setExpireEnabled: vi.fn(),
		startDate: '',
		setStartDate: vi.fn(),
		endDate: '',
		setEndDate: vi.fn(),
		isEncrypted: false,
		setIsEncrypted: vi.fn(),
		...overrides,
	};
}

function renderSection(editState = createEditState()) {
	return render(
		<FinalSettingsSection
			config={{
				statusOptions: STATUS_OPTIONS,
				permissions: { canUseEncryption: false },
				media: {},
			}}
			editState={editState}
		/>
	);
}

describe('FinalSettingsSection', () => {
	it('hides visibility expiration when the current status is private', () => {
		renderSection(createEditState({ mediaStatus: 'private', expireEnabled: true }));

		expect(screen.queryByText('Set Visibility Expiration')).not.toBeInTheDocument();
	});

	it('clears visibility expiration when private status is selected', () => {
		const editState = createEditState({ mediaStatus: 'public', expireEnabled: true });
		renderSection(editState);

		fireEvent.click(screen.getByRole('radio', { name: 'Private' }));

		expect(editState.setExpireEnabled).toHaveBeenCalledWith(false);
		expect(editState.setMediaStatus).toHaveBeenCalledWith('private');
	});

	describe('with a Creative Commons license', () => {
		const licensed = { noLicense: false, selectedLicenseId: '1' };

		it('notes that downloads are off and still lets the owner keep both settings', () => {
			const editState = createEditState({ ...licensed, allowDownload: false });
			renderSection(editState);

			expect(screen.getByRole('status')).toHaveTextContent(/Creative Commons license/);
			fireEvent.click(screen.getByRole('checkbox', { name: 'Allow Download' }));
			expect(editState.setAllowDownload).toHaveBeenCalledWith(true);
		});

		it('says nothing while downloads are on', () => {
			renderSection(createEditState({ ...licensed, allowDownload: true }));

			expect(screen.queryByRole('status')).not.toBeInTheDocument();
		});
	});

	it('says nothing about downloads for a film with all rights reserved', () => {
		renderSection(createEditState({ noLicense: true, selectedLicenseId: '1', allowDownload: false }));

		expect(screen.queryByRole('status')).not.toBeInTheDocument();
	});
});
