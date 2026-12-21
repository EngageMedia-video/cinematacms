import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { Button } from '../Button';
import { Dialog, DialogContent, DialogTrigger } from './Dialog';

describe('Dialog', () => {
	it('opens the dialog content from the trigger and renders it in a centered overlay', async () => {
		const user = userEvent.setup();

		render(
			<Dialog>
				<DialogTrigger>
					<Button>OPEN DIALOG</Button>
				</DialogTrigger>
				<DialogContent aria-label="Upload dialog">
					<div>
						<h2>Upload confirmation</h2>
						<p>Your media is ready to be reviewed before publishing.</p>
					</div>
				</DialogContent>
			</Dialog>
		);

		await user.click(screen.getByRole('button', { name: 'OPEN DIALOG' }));

		const dialog = screen.getByRole('dialog', { name: 'Upload dialog' });

		expect(dialog).toBeVisible();
		expect(document.body.querySelector('[data-dialog-overlay]')).not.toBeNull();
	});

	it('closes when the overlay is clicked', async () => {
		const user = userEvent.setup();

		render(
			<Dialog defaultOpen>
				<DialogContent aria-label="Upload dialog">Dialog body</DialogContent>
			</Dialog>
		);

		const overlay = document.body.querySelector('[data-dialog-overlay]');
		expect(screen.getByRole('dialog', { name: 'Upload dialog' })).toBeVisible();

		await user.click(overlay);

		expect(screen.queryByRole('dialog', { name: 'Upload dialog' })).toBeNull();
	});

	it('supports controlled open state changes', async () => {
		const user = userEvent.setup();
		const handleOpenChange = vi.fn();

		function ControlledDialog() {
			return (
				<Dialog open={true} onOpenChange={handleOpenChange}>
					<DialogTrigger>
						<Button>OPEN DIALOG</Button>
					</DialogTrigger>
					<DialogContent aria-label="Controlled dialog">Dialog body</DialogContent>
				</Dialog>
			);
		}

		render(<ControlledDialog />);

		const overlay = document.body.querySelector('[data-dialog-overlay]');
		await user.click(overlay);

		expect(handleOpenChange).toHaveBeenCalledWith(false);
		expect(screen.getByRole('dialog', { name: 'Controlled dialog' })).toBeVisible();
	});

	it('closes when escape is pressed', async () => {
		const user = userEvent.setup();

		render(
			<Dialog defaultOpen>
				<DialogContent aria-label="Escape dialog">Dialog body</DialogContent>
			</Dialog>
		);

		expect(screen.getByRole('dialog', { name: 'Escape dialog' })).toBeVisible();

		await user.keyboard('{Escape}');

		expect(screen.queryByRole('dialog', { name: 'Escape dialog' })).toBeNull();
	});

	it('calls the onOpenChange from the latest render when escape is pressed', async () => {
		const user = userEvent.setup();
		const firstHandler = vi.fn();
		const latestHandler = vi.fn();

		const { rerender } = render(
			<Dialog open={true} onOpenChange={firstHandler}>
				<DialogContent aria-label="Escape dialog">Dialog body</DialogContent>
			</Dialog>
		);
		rerender(
			<Dialog open={true} onOpenChange={latestHandler}>
				<DialogContent aria-label="Escape dialog">Dialog body</DialogContent>
			</Dialog>
		);

		await user.keyboard('{Escape}');

		expect(firstHandler).not.toHaveBeenCalled();
		expect(latestHandler).toHaveBeenCalledWith(false);
	});

	it('stays open when an inner widget already handled the Escape key', async () => {
		const user = userEvent.setup();

		render(
			<Dialog defaultOpen>
				<DialogContent aria-label="Nested escape dialog">
					<button
						type="button"
						onKeyDown={(event) => {
							if (event.key === 'Escape') {
								event.preventDefault();
							}
						}}
					>
						Inner menu
					</button>
				</DialogContent>
			</Dialog>
		);

		await user.keyboard('{Escape}');

		expect(screen.getByRole('dialog', { name: 'Nested escape dialog' })).toBeVisible();
	});

	it('traps focus inside the dialog and restores focus to the trigger on close', async () => {
		const user = userEvent.setup();
		const { container } = render(
			<div>
				<button type="button">Outside action</button>
				<Dialog>
					<DialogTrigger>
						<Button>OPEN DIALOG</Button>
					</DialogTrigger>
					<DialogContent aria-label="Focus dialog">
						<div>
							<button type="button">First action</button>
							<button type="button">Second action</button>
						</div>
					</DialogContent>
				</Dialog>
			</div>
		);

		const trigger = screen.getByRole('button', { name: 'OPEN DIALOG' });
		await user.click(trigger);

		expect(screen.getByRole('button', { name: 'First action' })).toHaveFocus();

		await user.tab();
		expect(screen.getByRole('button', { name: 'Second action' })).toHaveFocus();

		await user.tab();
		expect(screen.getByRole('button', { name: 'First action' })).toHaveFocus();

		await user.keyboard('{Escape}');
		expect(trigger).toHaveFocus();
		expect(container).not.toHaveAttribute('aria-hidden');
		expect(container).not.toHaveAttribute('inert');
	});

	it('hides the background from assistive tech while the dialog is open', () => {
		const { container } = render(
			<div>
				<button type="button">Outside action</button>
				<Dialog defaultOpen>
					<DialogContent aria-label="Modal dialog">Dialog body</DialogContent>
				</Dialog>
			</div>
		);

		expect(container).toHaveAttribute('aria-hidden', 'true');
		expect(container).toHaveAttribute('inert');
	});

	describe('a dialog opened over another', () => {
		// A panel dialog that asks a question in a second dialog before it closes.
		function PanelWithQuestion() {
			const [panelOpen, setPanelOpen] = useState(true);
			const [asking, setAsking] = useState(false);

			return (
				<div>
					<button type="button">Page action</button>
					{panelOpen ? null : <p>Panel closed</p>}
					<Dialog open={panelOpen} onOpenChange={setPanelOpen}>
						<DialogContent aria-label="Panel">
							<button type="button" onClick={() => setAsking(true)}>
								Ask
							</button>
							{asking ? (
								<Dialog open onOpenChange={(open) => setAsking(open)}>
									<DialogContent aria-label="Question">
										<button type="button" onClick={() => setAsking(false)}>
											Keep the panel
										</button>
										<button
											type="button"
											onClick={() => {
												setAsking(false);
												setPanelOpen(false);
											}}
										>
											Close the panel
										</button>
									</DialogContent>
								</Dialog>
							) : null}
						</DialogContent>
					</Dialog>
				</div>
			);
		}

		it('keeps focus in the dialog on top', async () => {
			const user = userEvent.setup();
			render(<PanelWithQuestion />);

			await user.click(screen.getByRole('button', { name: 'Ask' }));

			expect(screen.getByRole('button', { name: 'Keep the panel' })).toHaveFocus();
			await user.tab();
			expect(screen.getByRole('button', { name: 'Close the panel' })).toHaveFocus();
			await user.tab();
			expect(screen.getByRole('button', { name: 'Keep the panel' })).toHaveFocus();
		});

		it('closes only the dialog on top when Escape is pressed, then returns focus to it', async () => {
			const user = userEvent.setup();
			render(<PanelWithQuestion />);

			await user.click(screen.getByRole('button', { name: 'Ask' }));
			await user.keyboard('{Escape}');

			expect(screen.queryByRole('dialog', { name: 'Question' })).toBeNull();
			expect(screen.getByRole('dialog', { name: 'Panel' })).toBeVisible();
			expect(screen.getByRole('button', { name: 'Ask' })).toHaveFocus();
		});

		it('gives the page back when both close at once', async () => {
			const user = userEvent.setup();
			const { container } = render(<PanelWithQuestion />);

			await user.click(screen.getByRole('button', { name: 'Ask' }));
			await user.click(screen.getByRole('button', { name: 'Close the panel' }));

			expect(screen.queryByRole('dialog')).toBeNull();
			expect(screen.getByText('Panel closed')).toBeVisible();
			expect(container).not.toHaveAttribute('aria-hidden');
			expect(container).not.toHaveAttribute('inert');
			expect(document.body.style.overflow).toBe('');
		});
	});
});
