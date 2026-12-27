# Авторская сборка обычных форм

Этот документ описывает, как собрать обычную форму 1С «с нуля» из `Form.xml`
и проверить результат Конфигуратором. Он дополняет README: там описан целевой
формат и философия, здесь — рабочий процесс и грабли.

## 1. Контракт

- Публичный источник — `Form.xml` (объектная модель) плюс `Module.bsl` рядом:
  `Forms/<ИмяФормы>/Ext/Form.xml` и `Forms/<ИмяФормы>/Ext/Form/Module.bsl`.
- `id` элементов, `slot` реквизитов, `SerializationCounter`, индексы страниц и
  `DataSource` синтезируются, если их не указать.
- `Position` можно не писать: геометрия синтезируется (0×0 в начале координат
  либо растяжка для «коротких» типов). Для читаемой формы координаты лучше
  задать явно.
- В XML попадают только явно заданные значения; умолчания платформы остаются
  неявными.

## 2. Минимальная форма

```xml
<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Моя форма</Item></Title>
  <Events>
    <Event name="ПриОткрытии">ПриОткрытии</Event>
  </Events>
  <Attributes>
    <Attribute name="ДанныеТаблицыJSON">
      <Type><Pattern><PatternItem code="S"/></Pattern></Type>
    </Attribute>
    <Attribute name="СоставКолонок" saveValue="true">
      <Type><Pattern><PatternItem code="ValueTable"/></Pattern></Type>
    </Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <CommandBar name="КоманднаяПанель1">
        <Position left="0" top="0" width="760" height="25"/>
        <Buttons>
          <Groups>
            <Group>
              <Button name="Выполнить" default="1">
                <Title><Item lang="ru">Выполнить</Item></Title>
                <Action handler="КнопкаВыполнитьНажатие"/>
              </Button>
            </Group>
          </Groups>
        </Buttons>
      </CommandBar>
    </Page>
  </Pages>
</Form>
```

Полный рабочий пример с панелью, страницами, HTML-полем и таблицей:
`examples/authoring/Form.xml` и `examples/authoring/Form/Module.bsl`.

## 3. Реквизиты

| Что нужно | Как записать |
|---|---|
| Строка | `<PatternItem code="S"/>` (длина — `<PatternItem code="S" .../>` не задаётся, используйте `MaxLength` у поля) |
| Число / дата / булево | `N` / `D` / `B` |
| Ссылочный тип или реквизит объекта | `<PatternItem code="#" uuid="<UUID типа>"/>` |
| Таблица значений | `<PatternItem code="ValueTable"/>` — разворачивается в платформенный `#` + `acf6192e-81ca-46ef-93a6-5a6968b78663` |
| Сохранять значение реквизита формы | `saveValue="true"` у `<Attribute>` |
| Реквизит-объект (главный) | `controlData="false"` |

`code="#"` без `uuid` теперь даёт явную ошибку, а не молчаливый `anyType`.

Колонки `ТаблицаЗначений` задаются не у реквизита, а у табличного поля:
`<Table><DataPath>СоставКолонок</DataPath><Columns>…</Columns></Table>`. Платформа
проецирует колонки поля на таблицу значений; проверено round-trip через
Конфигуратор.

## 4. Привязка к реквизитам объекта

Поле, привязанное к реквизиту обработки/документа, требует явной ссылки:

```xml
<InputField name="Разработчик" dataLinkKind="2" dataLinkSlot="1"
            dataLinkUuid="5957fdf5-ad38-4091-aae2-bf48ed0743f9">
  <DataPath>Разработчик</DataPath>
</InputField>
```

`dataLinkUuid` — UUID реквизита из корневого XML обработки. Реквизиты формы
(не объекта) достаточно указать через `DataPath`: ссылка выводится из таблицы
реквизитов.

## 5. Панель со страницами

```xml
<Panel name="ПанельРезультата">
  <Position left="8" top="241" width="744" height="451"/>
  <Events><Event name="ПриСменеСтраницы">ПанельРезультатаПриСменеСтраницы</Event></Events>
  <Pages>
    <Page name="СтраницаТаблица">
      <Title><Item lang="ru">Таблица объектов</Item></Title>
      <!-- дочерние элементы страницы -->
    </Page>
    <Page name="СтраницаНастройкаКолонок">
      <Title><Item lang="ru">Настройка колонок</Item></Title>
    </Page>
  </Pages>
</Panel>
```

Платформа хранит панель с фиксированной ёмкостью 25 страниц: после выгрузки в
XML появятся пустые `Страница3…25`. Это нормально, не удаляйте их вручную.

## 6. Грабли

- **`<Autofill>` и `standardCommand` на `CommandBar`**: флаг автозаполнения пишется в `cinfo[3]`, а слот `cinfo[6]` всегда должен оставаться `"1"` (`"0"` ломает поток). При `<Autofill>true</Autofill>` рядом с `<Buttons>` writer сохраняет автокнопки (`actionPlacement="1"`, `commandSource="1"`, `rootKind="12"`, стандартная группа `b78f2e80-ec68-11d4-9dcf-0050bae2bc79`). Стандартные кнопки источника (`Добавить`, `Скопировать`, `Удалить`, `Отбор`/`УстановитьОтбор`, `ОтключитьОтбор`, `НастройкаСписка`, `ВывестиСписок`, `Закрыть` и др.) задаются через `standardCommand="..."` у кнопки или действия.
- **Линии и настройки табличного поля (`Table`)**: по умолчанию `ViewProfile=117644301` включает `HorizontalLines` и `VerticalLines` (`Header=true`, `AllowColumnSetup=true`, `AllowChangeColumnOrder=true`). Поддержаны `<HorizontalLines>`, `<VerticalLines>`, `<Header>`, `<Footer>`, `<AlternateRowColors>`, `<HorizontalScrollBar>`, `<VerticalScrollBar>`, `<InputRowsMode>`, `<SelectionMode>`, `<AllowChangeRows>`.
- **`Сохраняемые значения` реквизитов объекта** (например, `Аналитик`, `Разработчик` обработки) не моделируются: `saveValue="true"` работает только для реквизитов формы (в `--base` поддержан апгрейд даже компактной 5-польной записи). Для реквизитов объекта используйте `СохранитьЗначения`/`ВосстановитьЗначения` в модуле.
- **Горячие клавиши и оформление (0.5.0)**: `Shortcut` (`Ctrl+F7`, `Alt+A`, `F4`, `Shift+F1`) поддержан для `InputField` (`iinfo[33]`) и `Button` (`binfo[9]`); `ReadOnly` у `InputField` пишется в корректный слот `iinfo[13]`; `PicturePosition` и `MultiLine` — у `Button`; `PagesRepresentation` — у `Panel`; `ShowTitle` и `Border` — у `GroupBox`. События работают у `ListBox`, `CalendarField`, `TrackBar`, `GanttChart`, `Dendrogram` и `ActiveXControl` (`info[9]`).
- **Стандартные картинки** задаются `standardId`/`standardUuid`; символических имён (`StdPicture.Refresh`) в модели нет.
- **Свойства/типы из УФ без бинарного эквивалента в обычных формах**: `CancelButton`, `SkipOnInput`, `ContextMenu`, `ExtendedTooltip`, `GroupBox/Representation`, `CheckBox/ValueType`, `PeriodChooser` отсутствуют в бинарном формате платформы 8.3; события пока не сериализуются для `PivotChart`, `GroupBox`, `Splitter`, `ProgressBar`, `TextDocumentField`.
- Порядок дочерних элементов контрола в XSD — `xs:choice`, поэтому
  переставлять их можно свободно; порядок верхнего уровня `Form` —
  фиксированный (`Title, Width, Height, SerializationCounter,
  SerializationProfile, …, Events, Attributes, Pages`).

## 7. Проверка

Сборка:

```powershell
python -m onec_ordinary_forms.cli build-bin --xml Forms\Форма\Ext\Form.xml --out-bin build\Form.bin
```

Строгая проверка Конфигуратором (Windows):

```powershell
pwsh tools/platform_validate_windows.ps1 `
  -SourceRoot work\exported `
  -EpfName МояОбработка `
  -FormName Форма `
  -FormBin build\Form.bin `
  -PlatformPath 'C:\Program Files (x86)\1cv8\8.3.27.2170\bin'
```

Скрипт копирует выгрузку, подменяет `Forms\<Форма>\Ext\Form.bin`, загружает EPF
через `/LoadExternalDataProcessorOrReportFromFiles` и выгружает обратно через
`/DumpExternalDataProcessorOrReportToFiles`. Ошибка «Ошибка формата потока»
означает, что поток не принят платформой.

Ограничения проверки:

- Конфигуратор **не компилирует** модуль при загрузке EPF: синтаксис модуля
  этой проверкой не подтверждается. Открывайте обработку в толстом клиенте
  (обычное приложение) или проверяйте модули штатной командой Конфигуратора.
- Проверяется структура формы, а не рантайм-поведение. Интерактивные сценарии
  (списки выбора, `onclick`, сохранение настроек) требуют ручной проверки в
  обычном приложении.
- Обратная сборка автономных форм УПП в Конфигураторе 8.3.27: на выборке из
  15 разнообразных автономных форм (18 типов контролов, профили `16` и `18`,
  `ValueTable`/`ValueTree`/`ValueList`, `ActiveXControl`, `Panel`, `Table`)
  проходят **15/15** при хирургической сборке (`--base`) и **15/15** при
  полной сборке (`build-bin`), а также 4/4 ранее падавшие общие формы с
  `ValueList`/`ValueTree`. На формах, привязанных к метаданным конфигурации,
  EPF-стенд неприменим (теряет ссылки на метаданные); измеряйте корпус через
  `tools/corpus_validate.py`, который сравнивает не только загрузку, но и
  сигнатуру объектов.

## Компактные формы: используйте `--base`

Полная пересборка формы, у которой корневая запись имеет вид `16`, пока не
поддерживается: компактный профиль корневой панели имеет другую структуру
(см. `docs/compact-profiles.md`). Такие формы нужно править хирургически:

```powershell
python -m onec_ordinary_forms.cli build-bin --xml Form.xml --out-bin Form.bin `
  --base original\Ext\Form.bin
```

Добавление реквизитов формы и привязка к ним полей тоже поддерживаются.
Неизменённые записи (включая профиль панели) сохраняются байт-в-байт,
изменяются только отредактированные объекты.
## Панель: число закладок

Раньше писатель резервировал 25 слотов страниц «по профилю ёмкости», и
Конфигуратор показывал пустые закладки «Страница3…25». Проверка по реальным
формам показала обратное: платформа хранит **ровно столько слотов, сколько
страниц** (у формы с 5 страницами — 5 записей, длина профиля 75).

Исправлено: `panel_page_capacity` возвращает фактическое число страниц; профиль
зависимостей, раскладка страниц и хвостовые маркеры строятся по нему же.
Пересобранная форма по макету принята Конфигуратором и содержит ровно две
закладки.
## Кнопка по умолчанию и Ctrl+Enter

Платформа не хранит сочетание клавиш у кнопки обычной формы и не разрешает
назначить `Enter`/`Ctrl+Enter` в диалоге «Сочетание клавиш»: `Enter`, `Tab`,
`Esc`, `Space` зарезервированы. `Ctrl+Enter` — стандартное поведение
**кнопки по умолчанию**.

В бинарнике это флаг в метаданных кнопки:

```
["14", "ИмяКнопки", 4294967295, "0", "0", "1"]
```

последний элемент `"1"` = кнопка по умолчанию (`"0"` — обычная). В авторском
XML это `<DefaultButton>true</DefaultButton>`; writer переносит его в этот
флаг. На форме должна быть **ровно одна** такая кнопка — иначе `Ctrl+Enter`
срабатывает на последней.

Проверено в Конфигураторе: галка «По умолчанию» у «Выполнить» включает
`Ctrl+Enter`; отдельное сочетание клавиш не требуется.
## Растягивание формы: явные Bindings

Для новой формы без профиля на верхнем уровне можно использовать `Position@anchors` из [SKILL.md](../SKILL.md).
Без `anchors` и `<Bindings>` writer ставит фиксированные привязки (`target="none"`), и при
изменении размера окна элементы остаются на месте — контент не растягивается.

Чтобы форма растягивалась, в `<Position>` задаются `right`/`bottom` и шесть
`<Binding>` с `mode="0" modeName="edgeToEdge"`:

```xml
<Position left="8" top="241" right="1320" bottom="690" width="1312" height="449">
  <Bindings>
    <Binding coordinate="bottom" mode="0" modeName="edgeToEdge">
      <From relation="targetEdgeOffset" target="parent" side="bottom" offset="0"/>
      <To relation="targetEdgeOffset" target="none" side="none" offset="0"/>
    </Binding>
    <Binding coordinate="right" mode="0" modeName="edgeToEdge">
      <From relation="targetEdgeOffset" target="parent" side="right" offset="0"/>
      <To relation="targetEdgeOffset" target="none" side="none" offset="0"/>
    </Binding>
  </Bindings>
</Position>
```

`target`: `none` (фиксировано), `parent` (край родителя), `self` (собственный
край, фиксация размера), `element` (край другого элемента, задаётся
`targetId`/`targetName`). Координаты: `top`, `bottom`, `left`, `right`,
`verticalCenter`, `horizontalCenter`.

Типовые привязки для формы из макета:

- панель результата: `bottom` → `parent bottom`, `right` → `parent right`;
- правая рамка: `right` → `parent right`, `left` → `element` (правая граница
  левой рамки);
- текстовое поле: все четыре края → `element` (границы своей рамки).

Проверено на форме, сохранённой Конфигуратором: после таких привязок форма
растягивается вместе с окном.

## Кнопка по умолчанию: подтверждённая кодировка

Конфигуратор хранит «По умолчанию» в метаданных кнопки:

```
["14", "Выполнить", 4294967295, "0", "0", "1"]
```

последний `"1"` — кнопка по умолчанию. Это подтверждено формой, сохранённой
вручную в Конфигураторе, и корпусом УПП (920 таких записей). У кнопок командных
панелей поле `default` в дескрипторе платформа всегда пишет `"0"` — через
панель флаг не задаётся. Поэтому «Выполнить» должна быть отдельным `Button` с
`<DefaultButton>true</DefaultButton>`; writer пишет этот флаг сам.
## Регрессии при повторной сборке: Bindings и DefaultButton

Причина потери привязок и флагов при доработке: сборка из **авторского**
`Form.xml`, а не из текущего дампа формы. В авторском XML может не быть
`<Bindings>` и `<DefaultButton>`; writer тогда пишет геометрию по умолчанию:
все привязки `target="none"`, и форма перестаёт растягиваться. Именно так
потерялись привязки: в исходном `Form.xml` было 0 узлов `<Bindings>`, в
пересобранном `Form.bin` — все привязки `none`, а в форме, сохранённой
Конфигуратором, — `parent`/`element`/`self`.

Правильный порядок доработки существующей формы:

1. Выгрузить **текущий** EPF и взять `Forms/<Форма>/Ext/Form.xml` из дампа.
2. Править этот XML (в нём уже есть `Bindings`, `DefaultButton` и геометрия).
3. Собирать с базой: `build-bin --base <текущий Form.bin>`, а не полной
   пересборкой из старого авторского XML. Начиная с 0.4.8 `build-bin --base`
   сам сравнивает привязки и флаги кнопок с базой и **завершается с кодом 1**,
   если они потеряны. Осознанная потеря допускается флагом
   `--allow-layout-loss`.
4. Перед выдачей прогнать проверку регрессии (полезно и в CI):

```powershell
python tools/check_form_regressions.py <base Form.bin> <rebuilt Form.bin>
```

Скрипт сравнивает привязки каждого элемента и флаг «Кнопка по умолчанию» у
кнопок; при потере печатает различия и возвращает код 1.

`DefaultButton` хранится последним элементом метаданных кнопки
(`["14", "Выполнить", 4294967295, "0", "0", "1"]`). Если в XML кнопки нет
`<DefaultButton>true</DefaultButton>`, флаг в бинарник не попадёт.