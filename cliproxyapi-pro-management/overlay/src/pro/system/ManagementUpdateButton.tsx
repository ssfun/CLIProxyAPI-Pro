import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/Button';
import { useNotificationStore } from '@/stores';
import { checkManagementPanelUpdate } from './managementUpdate';

export function ManagementUpdateButton() {
  const { t } = useTranslation();
  const showNotification = useNotificationStore((state) => state.showNotification);
  const [checkingManagementUpdate, setCheckingManagementUpdate] = useState(false);

  const handleManagementUpdateCheck = async () => {
    setCheckingManagementUpdate(true);
    try {
      const result = await checkManagementPanelUpdate();
      if (result.updated) {
        showNotification(t('system_info.management_check_update_updated'), 'success');
        window.setTimeout(() => {
          const nextUrl = new URL(window.location.href);
          nextUrl.searchParams.set('_management_updated', Date.now().toString());
          window.location.replace(nextUrl.toString());
        }, 500);
      } else {
        showNotification(t('system_info.management_check_update_unchanged'), 'success');
      }
    } catch (error: unknown) {
      const message =
        error instanceof Error ? error.message : typeof error === 'string' ? error : '';
      showNotification(
        `${t('system_info.management_check_update_error')}${message ? `: ${message}` : ''}`,
        'error'
      );
    } finally {
      setCheckingManagementUpdate(false);
    }
  };

  const action = t('system_info.management_check_update_button');
  const label = `${t('splash.subtitle')} · ${action}`;
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      onClick={(event) => {
        event.stopPropagation();
        void handleManagementUpdateCheck();
      }}
      loading={checkingManagementUpdate}
      title={label}
      aria-label={label}
    >
      {label}
    </Button>
  );
}
