"""Local deck monitor. Load existing checkrep configuration without running its HTTP poller."""
import argparse
import hashlib
import importlib.util
import json
import logging
import smtplib
import sqlite3
import time
from email.mime.text import MIMEText


def scan(db, config):
    row = db.execute("SELECT last_id FROM deck_monitor WHERE id=1").fetchone()
    cursor = row[0] if row else 0
    rows = db.execute('''SELECT id,lobby,host_profile,client_profile,host_character,client_character,
                         host_sorted,client_sorted FROM matches WHERE id>? ORDER BY id LIMIT 100''', (cursor,)).fetchall()
    with db:
        for row in rows:
            ident, lobby, host, client, hc, cc, hcards, ccards = row
            complete = db.execute("SELECT complete FROM matches WHERE id=?", (ident,)).fetchone()[0]
            if complete:
                for side, name, char, cards in [('host', host, hc, hcards), ('client', client, cc, ccards)]:
                    remark = config.find_deck_remark(char, json.loads(cards))
                    if remark is None:
                        continue
                    body = '本地对局记录 #%s；大厅 %s；%s vs %s。玩家 %s 使用目标卡组；角色 %s；卡组 %s；备注：%s' % (ident, lobby, host, client, name, char, cards, remark or '无备注')
                    key = '%s:%s:%s' % (ident, side, hashlib.sha256((str(char)+cards+remark).encode()).hexdigest()[:16])
                    db.execute("INSERT OR IGNORE INTO deck_alerts(key,body) VALUES(?,?)", (key, body))
            cursor = ident
        db.execute("INSERT OR REPLACE INTO deck_monitor VALUES(1,?)", (cursor,))
    return len(rows)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--database', required=True)
    p.add_argument('--config', default='/root/checkrep.py')
    args = p.parse_args()
    spec = importlib.util.spec_from_file_location('existing_checkrep', args.config)
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)
    db = sqlite3.connect(args.database, timeout=5)
    db.executescript('''
      CREATE TABLE IF NOT EXISTS deck_monitor(id INTEGER PRIMARY KEY CHECK(id=1),last_id INTEGER);
      CREATE TABLE IF NOT EXISTS deck_alerts(key TEXT PRIMARY KEY,body TEXT,sent INTEGER DEFAULT 0,attempts INTEGER DEFAULT 0,retry_at REAL DEFAULT 0);
    ''')
    logging.info('Local deck monitor started; no external replay API requests')
    while True:
        try:
            n = scan(db, config)
            for key, body in db.execute('SELECT key,body FROM deck_alerts WHERE sent=0 AND retry_at<=? LIMIT 10', (time.time(),)).fetchall():
                try:
                    msg = MIMEText(body, 'plain', 'utf-8')
                    msg['From'], msg['To'], msg['Subject'] = config.sender, ','.join(config.alert_receivers), '目标卡组警报（本地）'
                    msg['Message-ID'] = '<soku-deck-%s@localhost>' % key.replace(':', '-')
                    with smtplib.SMTP_SSL(config.host, config.port, timeout=15) as smtp:
                        smtp.login(config.sender, config.password)
                        refused = smtp.sendmail(config.sender, config.alert_receivers, msg.as_string())
                        if refused:
                            raise OSError('Some recipients refused delivery')
                    with db:
                        db.execute('UPDATE deck_alerts SET sent=1 WHERE key=?', (key,))
                    logging.info('Local deck alert sent key=%s', key)
                except (smtplib.SMTPException, OSError):
                    with db:
                        db.execute('UPDATE deck_alerts SET attempts=attempts+1,retry_at=? WHERE key=?', (time.time()+300, key))
                    logging.exception('Local mail failed; queued for retry key=%s', key)
            if n:
                logging.info('Local deck monitor processed %s records', n)
        except (sqlite3.Error, ValueError):
            logging.exception('Local deck monitor failed')
        time.sleep(5)


if __name__ == '__main__':
    main()
