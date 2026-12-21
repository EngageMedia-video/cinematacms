import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { PasswordDialog } from './PasswordDialog';

describe('PasswordDialog', () => {
	it('names the dialog for assistive technology', () => {
		render(<PasswordDialog open friendlyToken="xK2m9Qa1" onSuccess={() => {}} />);

		expect(screen.getByRole('dialog', { name: 'Enter password to view media' })).toBeInTheDocument();
	});
});
