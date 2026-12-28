---
name: ordinary-forms
description: Разбирать, править и создавать обычные формы 1С в Form.bin. Использовать для табличных полей, колонок, вкладок, привязок, событий, Module.bsl и форм внешних обработок. Для управляемых форм нужен другой инструмент.
---

# Обычные формы 1С

Требуются Python 3.10+ и lxml. Установка из каталога навыка — `python -m pip install .`. Без установки укажи `src` в `PYTHONPATH` и вызывай `python -m onec_ordinary_forms.cli`.

Сохрани оригинал. Работай с копией. Начни с `ordinary-forms brief Form.bin`. Для конкретного поля добавь `--find Имя --limit 5`. Не выводи целиком XML, двоичные потоки и описания редакторов.

**Пара свойств** — одна команда с проверкой результата.

```powershell
ordinary-forms edit Form.bin -o result.bin --set Строки.Код.Ширина=24 --set Строки.Код.ТолькоПросмотр=да
```

Для колонок доступны Ширина, Заголовок, Видимость, ТолькоПросмотр. Для надписи, кнопки, рамки и флажка — Заголовок и Видимость. Флаги задавай как да или нет.

**Структура или модуль** — разбери в отдельный каталог, измени нужный фрагмент XML или `work/Form/Module.bsl`, сохрани профили и идентификаторы.

```powershell
ordinary-forms dump Form.bin -o work/Form.xml
ordinary-forms build work/Form.xml --base Form.bin -o result.bin
```

**Новая форма** — `ordinary-forms new work --title "Прайс" --columns Код,Товар,Цена`. Колонки строковые. После правок собери `ordinary-forms build work/Form.xml -o result.bin`. Для таблицы задай `anchors="left right top bottom"`, для нижней кнопки — `anchors="right bottom"`.

Проверь `ordinary-forms lint result.bin --size 1200x720` и сверь изменённые свойства. При ошибке сохрани оригинал и сообщи причину. Не отключай защиту автоматически.

[XML и привязки](docs/authoring.md) · [Пример с вкладками](examples/tabs/Form.xml) · [Границы проверки](docs/validation.md)
