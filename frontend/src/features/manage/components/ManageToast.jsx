import { Icon } from '../../shared/components';
import { cn } from '../../shared/utils/classNames';

/** A message after an action, with an optional action such as Try again. A failure is announced as an alert. */
export function ManageToast({ message, tone = 'default', actionLabel, onAction, onDismiss }) {
	return (
		<div
			role={tone === 'danger' ? 'alert' : 'status'}
			className={cn(
				'fixed right-6 bottom-6 z-[60] flex items-center gap-3 rounded-lg py-2 pr-2 pl-4 shadow-lg transition-[opacity,translate] duration-200 starting:translate-y-2 starting:opacity-0 max-sm:inset-x-4 max-sm:bottom-4 motion-reduce:transition-opacity',
				tone === 'danger' ? 'bg-bg-danger-subtle text-text-danger' : 'bg-bg-surface-inverse text-text-inverse'
			)}
		>
			<span className="body-body-14-medium min-w-0 [overflow-wrap:anywhere]">{message}</span>
			{actionLabel ? (
				<button
					type="button"
					className="body-body-14-bold min-h-9 shrink-0 cursor-pointer uppercase rounded-ds-4 border-0 bg-transparent px-2 text-current hover:bg-bg-surface-hover/10 max-sm:min-h-11"
					onClick={onAction}
				>
					{actionLabel}
				</button>
			) : null}
			<button
				type="button"
				aria-label="Dismiss"
				className="inline-flex size-9 shrink-0 cursor-pointer items-center justify-center rounded-ds-4 border-0 bg-transparent text-current hover:bg-bg-surface-hover/10 max-sm:size-11"
				onClick={onDismiss}
			>
				<Icon name="close" size={16} decorative />
			</button>
		</div>
	);
}
