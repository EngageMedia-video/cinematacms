import { Button, ConfirmationDialogContent, Dialog } from '../../shared/components';

// Approve is filled green, reject and every destructive answer filled red, save an outline
// in blue, and delete red text. The fills are the strong steps, which keep white text
// readable; the hover of approve has no token, so it takes the palette step one darker.
export const APPROVE_FILL = 'border-transparent bg-bg-success-strong text-text-on-primary hover:bg-cinemata-green-900';
export const DANGER_FILL = 'border-transparent bg-bg-danger-strong text-text-on-primary hover:bg-bg-danger-hover';
export const ACTION_CLASSES = 'h-10 px-4 py-0 focus-visible:ring-2 focus-visible:ring-ring-focus';
export const APPROVE_ACTION_CLASSES = `${ACTION_CLASSES} ${APPROVE_FILL}`;
export const DANGER_ACTION_CLASSES = `${ACTION_CLASSES} ${DANGER_FILL}`;
export const OUTLINE_ACTION_CLASSES = `${ACTION_CLASSES} border-current bg-transparent text-text-info hover:border-bg-primary hover:bg-bg-primary hover:text-text-on-primary`;
export const CONFIRM_ACTION_CLASSES = `${ACTION_CLASSES} border-transparent bg-bg-primary text-text-on-primary hover:bg-bg-primary-hover`;
export const DELETE_TRIGGER_CLASSES =
	'h-10 px-3 py-0 text-text-danger hover:text-text-danger focus-visible:ring-2 focus-visible:ring-ring-focus';

const SAVE = {
	intent: 'save',
	label: 'SAVE CHANGES',
	busyLabel: 'SAVING...',
	variant: 'secondary-outline',
	className: OUTLINE_ACTION_CLASSES,
};
const REJECT = {
	intent: 'reject',
	label: 'REJECT',
	busyLabel: 'REJECTING...',
	variant: 'primary',
	className: DANGER_ACTION_CLASSES,
};
const APPROVE = {
	intent: 'approve',
	label: 'APPROVE',
	busyLabel: 'APPROVING...',
	variant: 'primary',
	className: APPROVE_ACTION_CLASSES,
};

// The last action is the main one, and Enter in a field submits with it.
export const ACTIONS_BY_STATUS = {
	waiting_approval: [SAVE, REJECT, APPROVE],
	approved: [REJECT, SAVE],
	rejected: [SAVE, APPROVE],
};

/** The action row of a form that is not the impact form, drawn the way the impact form draws its own. */
export function FormActions({ actions, pendingIntent, submitting, onAction }) {
	return (
		<div className="flex w-full flex-wrap items-center justify-end gap-2">
			{actions.map((action, index) => {
				const primary = index === actions.length - 1;
				return (
					<Button
						key={action.intent}
						type={primary ? 'submit' : 'button'}
						variant={action.variant}
						className={action.className}
						disabled={submitting}
						onClick={primary ? undefined : (event) => onAction(event, action.intent)}
					>
						{submitting && pendingIntent === action.intent ? action.busyLabel : action.label}
					</Button>
				);
			})}
		</div>
	);
}

/**
 * The question asked before an entry is saved, approved, rejected, deleted or closed with
 * unsaved changes: the confirmation dialog of the film page, over the drawer. Focus starts
 * on the answer that changes nothing, and Escape, the overlay and that answer call `onCancel`.
 */
export function ReviewConfirmDialog({
	title,
	message,
	cancelLabel,
	confirmLabel,
	confirmClassName,
	disabled,
	onCancel,
	onConfirm,
}) {
	return (
		<Dialog
			open
			onOpenChange={(open) => {
				if (!open) onCancel();
			}}
		>
			<ConfirmationDialogContent
				aria-label={title}
				title={title}
				subtitle={message}
				actions={
					<>
						<Button
							variant="secondary-outline"
							className={ACTION_CLASSES}
							disabled={disabled}
							onClick={onCancel}
						>
							{cancelLabel}
						</Button>
						<Button className={confirmClassName} disabled={disabled} onClick={onConfirm}>
							{confirmLabel}
						</Button>
					</>
				}
			/>
		</Dialog>
	);
}
