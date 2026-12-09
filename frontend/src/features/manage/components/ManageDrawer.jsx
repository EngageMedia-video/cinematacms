import cornerDecoration from '../../shared/components/ConfirmationDialog/assets/confirmation-corner.webp';
import { Dialog, DialogContent } from '../../shared/components';

/**
 * A panel over the list, from the right on a wide screen and from the bottom on
 * a phone. It uses the confirmation dialog's card, overlay and ripple, and the
 * shared Dialog's focus trap: focus moves in, stays in, and returns on close.
 * Escape and the overlay call `onRequestClose`, so the caller can ask first.
 */
export function ManageDrawer({ open, label, onRequestClose, children }) {
	return (
		<Dialog
			open={open}
			onOpenChange={(nextOpen) => {
				if (!nextOpen) onRequestClose();
			}}
		>
			<DialogContent
				aria-label={label}
				containerClassName="items-stretch justify-end p-0 max-sm:items-end"
				className="flex h-full w-full max-w-[480px] flex-col overflow-hidden rounded-l-2xl border-[0.5px] border-r-0 border-border-subtle bg-linear-to-br from-bg-surface-raised to-bg-surface shadow-2xl transition-transform duration-300 ease-[cubic-bezier(0.32,0.72,0,1)] starting:translate-x-full max-sm:h-auto max-sm:max-h-[85vh] max-sm:max-w-none max-sm:rounded-t-2xl max-sm:rounded-bl-none max-sm:border-r-[0.5px] max-sm:border-b-0 max-sm:starting:translate-x-0 max-sm:starting:translate-y-full motion-reduce:transition-none"
			>
				<img
					src={cornerDecoration}
					alt=""
					aria-hidden="true"
					width={320}
					height={320}
					// The ripple art is light-toned, so light mode inverts it, as the confirmation dialog does.
					className="pointer-events-none absolute right-0 bottom-0 w-[160px] max-w-[52%] object-contain invert dark:invert-0"
					decoding="async"
				/>
				<div className="relative z-10 flex min-h-0 flex-1 flex-col overflow-y-auto">{children}</div>
			</DialogContent>
		</Dialog>
	);
}
