/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "qSlicerCircleModule.h"

// Qt includes
#include <QDebug>

// Circle Logic includes
#include "vtkSlicerCircleLogic.h"

// Circle Widgets includes
#include "qMRMLMarkupsCircleWidget.h"

// Markups Widgets includes
#include "qMRMLMarkupsOptionsWidgetsFactory.h"

#include <qSlicerModuleManager.h>
#include <qSlicerApplication.h>

//-----------------------------------------------------------------------------
class qSlicerCircleModulePrivate
{
public:
  qSlicerCircleModulePrivate();
};

//-----------------------------------------------------------------------------
// qSlicerCircleModulePrivate methods

//-----------------------------------------------------------------------------
qSlicerCircleModulePrivate::qSlicerCircleModulePrivate() {}

//-----------------------------------------------------------------------------
// qSlicerCircleModule methods

//-----------------------------------------------------------------------------
qSlicerCircleModule::qSlicerCircleModule(QObject* _parent)
  : Superclass(_parent)
  , d_ptr(new qSlicerCircleModulePrivate)
{
}

//-----------------------------------------------------------------------------
qSlicerCircleModule::~qSlicerCircleModule() {}

//-----------------------------------------------------------------------------
bool qSlicerCircleModule::isHidden() const
{
  // The module has no GUI.
  // Widget options will be shown in Markups module.
  return true;
}

//-----------------------------------------------------------------------------
QString qSlicerCircleModule::helpText() const
{
  return "This module registers the Circle markup type used by SimVascular for circular contour placement.";
}

//-----------------------------------------------------------------------------
QString qSlicerCircleModule::acknowledgementText() const
{
  return "This work has been partially funded by The Research Council of Norway (grant nr. 311393)";
}

//-----------------------------------------------------------------------------
QStringList qSlicerCircleModule::contributors() const
{
  QStringList moduleContributors;
  moduleContributors << QString("Rafael Palomar (Oslo University Hospital / NTNU)");
  return moduleContributors;
}

//-----------------------------------------------------------------------------
QIcon qSlicerCircleModule::icon() const
{
  return QIcon(":/Icons/Circle.png");
}

//-----------------------------------------------------------------------------
QStringList qSlicerCircleModule::categories() const
{
  return QStringList() << "SimVascular";
}

//-----------------------------------------------------------------------------
QStringList qSlicerCircleModule::dependencies() const
{
  return QStringList() << "Markups";
}

//-----------------------------------------------------------------------------
void qSlicerCircleModule::setup()
{
  this->Superclass::setup();

  // Create and configure the options widgets
  auto optionsWidgetFactory = qMRMLMarkupsOptionsWidgetsFactory::instance();
  optionsWidgetFactory->registerOptionsWidget(new qMRMLMarkupsCircleWidget());
}

//-----------------------------------------------------------------------------
qSlicerAbstractModuleRepresentation* qSlicerCircleModule::createWidgetRepresentation()
{
  return nullptr;
}

//-----------------------------------------------------------------------------
vtkMRMLAbstractLogic* qSlicerCircleModule::createLogic()
{
  return vtkSlicerCircleLogic::New();
}
