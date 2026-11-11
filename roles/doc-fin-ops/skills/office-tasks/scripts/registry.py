#!/usr/bin/env python3
"""Строки «Реестра самозанятых и ИП» за месяц: ФИО, вид услуг, сумма, комментарий.

Использование:
    python3 registry.py "октябрь 2026"             # все строки месяца
    python3 registry.py "октябрь 2026" Караваева    # только совпадения по ФИО
    python3 registry.py --sheets                    # список листов

Читает напрямую через Sheets API сервисным аккаунтом: MCP google-sheets
бывает недоступен (Connection reset). Только чтение.
"""
import sys

from google.oauth2 import service_account
from googleapiclient.discovery import build

KEY = '/Users/bellafatt/skilful-grammar-489817-b9-07d296f201a7.json'
SPREADSHEET_ID = '1SnO7zc7_LzXpwELremwGjQTAULY5aGQIxMPFzneeFf4'


def sheets_api():
    creds = service_account.Credentials.from_service_account_file(
        KEY, scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'])
    return build('sheets', 'v4', credentials=creds).spreadsheets()


def main():
    api = sheets_api()
    titles = [s['properties']['title'] for s in api.get(spreadsheetId=SPREADSHEET_ID).execute()['sheets']]
    if len(sys.argv) < 2 or sys.argv[1] == '--sheets':
        print('\n'.join(titles))
        return
    wanted = sys.argv[1].strip().lower()
    # у части листов пробел в конце названия («сентябрь 2026 »)
    sheet = next((t for t in titles if t.strip().lower() == wanted), None)
    if sheet is None:
        sys.exit(f'Лист «{sys.argv[1]}» не найден. Есть: {", ".join(titles[:12])}…')
    name = sys.argv[2].lower() if len(sys.argv) > 2 else None

    rows = api.values().get(spreadsheetId=SPREADSHEET_ID, range=f"'{sheet}'").execute().get('values', [])
    header = [h.strip() for h in rows[0]] if rows else []

    def col(row, title):
        i = header.index(title) if title in header else -1
        return row[i].strip() if 0 <= i < len(row) else ''

    for n, row in enumerate(rows[1:], start=2):
        fio = row[0].strip() if row else ''
        if not fio or (name and name not in fio.lower()):
            continue
        comment = col(row, 'Назначение платежа/Комментарий') or col(row, 'Назначение платежа')
        print(f'стр. {n} | {fio} | {col(row, "Вид услуг")} | {col(row, "Форма занятости")} '
              f'| дог. {col(row, "№ Договора")} | сумма {col(row, "Сумма")} '
              f'| статус {col(row, "коммент")} | выплата {col(row, "Дата вып")}')
        if comment:
            print('    комментарий: ' + comment.replace('\n', ' / '))


if __name__ == '__main__':
    main()
